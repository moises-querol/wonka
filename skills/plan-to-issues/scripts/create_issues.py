"""Create GitHub milestones, issues and "blocked by" links from a plan file.

Plan file (JSON):

{
  "repo": "owner/name",
  "milestones": [{"title": "MVP 1: ...", "description": "Done when ..."}],
  "issues": [
    {"key": "db", "milestone": "MVP 1: ...", "title": "feat(db): ...",
     "deps": ["other-key"], "labels": ["question"], "body": "## Goal\\n..."}
  ]
}

Without flags it only validates. --create creates whatever is missing and adds
missing links; a <plan>.state.json file next to the plan records progress, so
re-running never duplicates anything. --update k1,k2 rewrites those issues'
titles and bodies from the plan.
"""

import json
import subprocess
import sys
from pathlib import Path


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def check(condition: bool, message: str) -> None:
    if not condition:
        sys.exit(f"Invalid plan: {message}")


def validate(plan: dict) -> None:
    milestones = {m["title"] for m in plan["milestones"]}
    seen: set[str] = set()
    for issue in plan["issues"]:
        key = issue["key"]
        check(key not in seen, f"duplicate key {key}")
        check(issue["milestone"] in milestones, f"{key}: unknown milestone")
        check(len(issue["title"]) <= 100, f"{key}: title over 100 characters")
        for dep in issue.get("deps", []):
            check(dep in seen, f"{key}: dependency {dep} must be defined earlier")
        seen.add(key)
    links = sum(len(i.get("deps", [])) for i in plan["issues"])
    print(f"OK: {len(plan['issues'])} issues, {links} links, no cycles")


def create(plan: dict, state_path: Path, update: list[str]) -> None:
    repo = plan["repo"]
    state = json.loads(state_path.read_text()) if state_path.exists() else {"issues": {}, "links": []}

    def save() -> None:
        state_path.write_text(json.dumps(state, indent=1))

    existing = json.loads(run("gh", "api", f"repos/{repo}/milestones?state=all"))
    titles = {m["title"] for m in existing}
    for m in plan["milestones"]:
        if m["title"] not in titles:
            run("gh", "api", "-X", "POST", f"repos/{repo}/milestones",
                "-f", f"title={m['title']}", "-f", f"description={m.get('description', '')}")

    for issue in plan["issues"]:
        key = issue["key"]
        if key not in state["issues"]:
            args = ["gh", "issue", "create", "--repo", repo, "--title", issue["title"],
                    "--milestone", issue["milestone"], "--body", issue["body"]]
            for label in issue.get("labels", []):
                args += ["--label", label]
            url = run(*args)
            state["issues"][key] = int(url.rsplit("/", 1)[1])
            save()
            print(state["issues"][key], issue["title"])
        elif key in update:
            run("gh", "issue", "edit", str(state["issues"][key]), "--repo", repo,
                "--title", issue["title"], "--body", issue["body"])
            print("updated", state["issues"][key], issue["title"])

    for issue in plan["issues"]:
        for dep in issue.get("deps", []):
            link = f"{issue['key']}<{dep}"
            if link in state["links"]:
                continue
            blocker_id = run("gh", "api", f"repos/{repo}/issues/{state['issues'][dep]}", "--jq", ".id")
            run("gh", "api", "-X", "POST",
                f"repos/{repo}/issues/{state['issues'][issue['key']]}/dependencies/blocked_by",
                "-F", f"issue_id={blocker_id}")
            state["links"].append(link)
            save()

    expected = sum(len(i.get("deps", [])) for i in plan["issues"])
    found = sum(
        int(run("gh", "api", f"repos/{repo}/issues/{n}/dependencies/blocked_by", "--jq", "length"))
        for n in state["issues"].values()
    )
    print(f"Done: {found} blocked-by links on GitHub, {expected} in the plan")


def main() -> None:
    plan_path = Path(sys.argv[1])
    plan = json.loads(plan_path.read_text())
    validate(plan)
    if "--create" in sys.argv:
        update = sys.argv[sys.argv.index("--update") + 1].split(",") if "--update" in sys.argv else []
        create(plan, plan_path.with_suffix(".state.json"), update)


if __name__ == "__main__":
    main()
