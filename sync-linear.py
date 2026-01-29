#!/usr/bin/env python3
"""
Sync Hugo content to Linear issues.

This script parses Hugo front matter, extracts Linear issue IDs,
and updates the corresponding Linear issues when content is published.
"""

import os
import re
import sys
import yaml
import requests
from pathlib import Path
from urllib.parse import quote

LINEAR_API_URL = "https://api.linear.app/graphql"


def parse_front_matter(content: str) -> dict:
    """Extract YAML front matter from Hugo markdown content."""
    match = re.match(r'^---\s*\n(.*?)\n---\s*\n', content, re.DOTALL)
    if not match:
        return {}
    try:
        return yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return {}


def get_linear_api_key() -> str:
    """Get Linear API key from environment."""
    key = os.environ.get("LINEAR_API_KEY")
    if not key:
        print("Error: LINEAR_API_KEY environment variable not set")
        sys.exit(1)
    return key


def get_site_url() -> str:
    """Get site URL from environment."""
    url = os.environ.get("SITE_URL")
    if not url:
        print("Error: SITE_URL environment variable not set")
        sys.exit(1)
    return url.rstrip("/")


def get_frontmatter_key() -> str:
    """Get the frontmatter key name for Linear issue IDs."""
    return os.environ.get("FRONTMATTER_KEY", "linearIssueId")


def get_transition_to_done() -> bool:
    """Check whether to auto-transition issues to Done."""
    return os.environ.get("TRANSITION_TO_DONE", "true").lower() == "true"


def graphql_request(query: str, variables: dict, api_key: str) -> dict:
    """Make a GraphQL request to Linear API."""
    headers = {
        "Authorization": api_key,
        "Content-Type": "application/json",
    }
    response = requests.post(
        LINEAR_API_URL,
        json={"query": query, "variables": variables},
        headers=headers,
    )
    response.raise_for_status()
    return response.json()


def get_issue_by_identifier(identifier: str, api_key: str) -> dict | None:
    """Get a Linear issue by its identifier (e.g., CON-65)."""
    query = """
    query GetIssue($identifier: String!) {
        issue(id: $identifier) {
            id
            identifier
            title
            description
            state {
                id
                name
                type
            }
        }
    }
    """
    result = graphql_request(query, {"identifier": identifier}, api_key)
    if "errors" in result:
        print(f"Error fetching issue {identifier}: {result['errors']}")
        return None
    return result.get("data", {}).get("issue")


def get_done_state_for_team(team_key: str, api_key: str) -> str | None:
    """Get the 'Done' state ID for a team."""
    query = """
    query GetTeamStates($teamKey: String!) {
        team(id: $teamKey) {
            states {
                nodes {
                    id
                    name
                    type
                }
            }
        }
    }
    """
    result = graphql_request(query, {"teamKey": team_key}, api_key)
    if "errors" in result:
        # Try fetching by searching for the team
        query_by_key = """
        query GetTeams {
            teams {
                nodes {
                    id
                    key
                    states {
                        nodes {
                            id
                            name
                            type
                        }
                    }
                }
            }
        }
        """
        result = graphql_request(query_by_key, {}, api_key)
        if "errors" in result:
            return None
        teams = result.get("data", {}).get("teams", {}).get("nodes", [])
        for team in teams:
            if team.get("key") == team_key:
                states = team.get("states", {}).get("nodes", [])
                for state in states:
                    if state.get("type") == "completed":
                        return state.get("id")
        return None

    states = result.get("data", {}).get("team", {}).get("states", {}).get("nodes", [])
    for state in states:
        if state.get("type") == "completed":
            return state.get("id")
    return None


def update_issue(issue_id: str, description: str, state_id: str | None, api_key: str) -> bool:
    """Update a Linear issue's description and optionally its state."""
    mutation = """
    mutation UpdateIssue($id: String!, $input: IssueUpdateInput!) {
        issueUpdate(id: $id, input: $input) {
            success
            issue {
                id
                identifier
                title
                state {
                    name
                }
            }
        }
    }
    """
    input_data = {"description": description}
    if state_id:
        input_data["stateId"] = state_id

    result = graphql_request(mutation, {"id": issue_id, "input": input_data}, api_key)
    if "errors" in result:
        print(f"Error updating issue: {result['errors']}")
        return False

    success = result.get("data", {}).get("issueUpdate", {}).get("success", False)
    if success:
        issue = result.get("data", {}).get("issueUpdate", {}).get("issue", {})
        print(f"  Updated: {issue.get('identifier')} - {issue.get('title')}")
        if state_id:
            print(f"  State: {issue.get('state', {}).get('name')}")
    return success


def build_description(front_matter: dict, file_path: str, site_url: str) -> str:
    """Build a Linear issue description from Hugo front matter."""
    title = front_matter.get("title", "Untitled")
    description = front_matter.get("description", "")
    summary = front_matter.get("summary", "")
    date = front_matter.get("date", "")

    # Construct the live URL from the file path
    # content/posts/goreleaser/index.md -> /posts/goreleaser/
    path_obj = Path(file_path)
    if path_obj.name == "index.md" or path_obj.name == "_index.md":
        url_path = str(path_obj.parent).replace("content/", "/")
    else:
        url_path = str(path_obj.with_suffix("")).replace("content/", "/")

    live_url = f"{site_url}{url_path}/"

    lines = [
        f"# {title}",
        "",
        f"**Published**: {date}" if date else "",
        "",
        f"**Live URL**: {live_url}",
        "",
    ]

    if description:
        lines.extend(["## Description", description, ""])

    if summary and summary != description:
        lines.extend(["## Summary", summary, ""])

    # Add tags and categories
    tags = front_matter.get("tags", [])
    categories = front_matter.get("categories", [])

    if categories:
        lines.extend([f"**Categories**: {', '.join(categories)}", ""])
    if tags:
        lines.extend([f"**Tags**: {', '.join(tags)}", ""])

    lines.extend([
        "---",
        "*Updated automatically on publish*"
    ])

    return "\n".join(line for line in lines if line is not None)


def sync_file(file_path: str, api_key: str, site_url: str, frontmatter_key: str, transition_to_done: bool) -> bool:
    """Sync a single Hugo content file to Linear."""
    print(f"Processing: {file_path}")

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        print(f"  Skipped: File not found")
        return False

    front_matter = parse_front_matter(content)

    # Check for Linear issue ID
    linear_id = front_matter.get(frontmatter_key)
    if not linear_id:
        print(f"  Skipped: No {frontmatter_key} in front matter")
        return False

    # Check draft status
    is_draft = front_matter.get("draft", False)
    if is_draft:
        print(f"  Skipped: File is a draft")
        return False

    # Get the issue from Linear
    issue = get_issue_by_identifier(linear_id, api_key)
    if not issue:
        print(f"  Error: Could not find Linear issue {linear_id}")
        return False

    # Build the new description
    description = build_description(front_matter, file_path, site_url)

    # Determine if we should transition to Done
    state_id = None
    if transition_to_done:
        current_state_type = issue.get("state", {}).get("type", "")
        if current_state_type != "completed" and current_state_type != "canceled":
            # Extract team key from identifier (e.g., CON-65 -> CON)
            team_key = linear_id.split("-")[0]
            state_id = get_done_state_for_team(team_key, api_key)
            if state_id:
                print(f"  Will transition to Done state")

    # Update the issue
    return update_issue(issue["id"], description, state_id, api_key)


def main():
    """Main entry point."""
    if len(sys.argv) < 2:
        print("Usage: sync-linear.py <file1> [file2] ...")
        print("       sync-linear.py --all")
        sys.exit(1)

    api_key = get_linear_api_key()
    site_url = get_site_url()
    frontmatter_key = get_frontmatter_key()
    transition_to_done = get_transition_to_done()

    # Handle --all flag to sync all content
    if sys.argv[1] == "--all":
        content_dir = Path("content")
        files = list(content_dir.rglob("*.md"))
        file_paths = [str(f) for f in files]
    else:
        file_paths = sys.argv[1:]

    success_count = 0

    for file_path in file_paths:
        result = sync_file(file_path, api_key, site_url, frontmatter_key, transition_to_done)
        if result:
            success_count += 1

    print(f"\nSync complete: {success_count} updated, {len(file_paths) - success_count} skipped/failed")


if __name__ == "__main__":
    main()
