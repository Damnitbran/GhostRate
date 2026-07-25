"""Put Ghost on GitHub and turn on Pages.

Run `gh auth login` first - authenticating is yours to do, not this script's.

What it does, in order:

  1. reads your GitHub login and numeric id
  2. rewrites the existing commits to use your @users.noreply.github.com address,
     so a personal email does not end up permanently in a public history
  3. renames the branch to main
  4. creates the repository and pushes
  5. enables GitHub Pages on the docs/ folder

Everything is a no-op if it has already been done, so a failed run can simply be
repeated.

    python scripts/publish_to_github.py --name ghostrate
    python scripts/publish_to_github.py --name ghostrate --private
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def current_git_email() -> str:
    """The address commits are currently authored under.

    Read from git config rather than hardcoded. A script whose entire purpose is
    keeping a personal address out of a public repository has no business
    containing one - which it did, until someone thought to check.
    """
    proc = subprocess.run(["git", "config", "user.email"], cwd=ROOT,
                          capture_output=True, text=True)
    return (proc.stdout or "").strip()


def find_gh() -> str:
    """Locate the GitHub CLI.

    A freshly installed gh is on the machine PATH but not in the PATH of a shell
    that started before the install, so fall back to the standard locations
    rather than telling the user it is missing when it is not.
    """
    found = shutil.which("gh")
    if found:
        return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GitHub CLI" / "gh.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "GitHub CLI" / "gh.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "GitHub CLI" / "gh.exe",
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    raise SystemExit(
        "GitHub CLI not found. Install it with:\n\n"
        "    winget install --id GitHub.cli\n\n"
        "then open a new terminal and re-run this script.")


GH = find_gh()


def run(cmd, *, capture=True, check=True, **kw):
    if cmd and cmd[0] == "gh":
        cmd = [GH, *cmd[1:]]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=capture, text=True, **kw)
    if check and proc.returncode:
        out = (proc.stdout or "") + (proc.stderr or "")
        raise SystemExit(f"failed: {' '.join(cmd)}\n{out.strip()}")
    return (proc.stdout or "").strip()


def gh_json(path: str):
    return json.loads(run(["gh", "api", path]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="ghostrate")
    ap.add_argument("--private", action="store_true",
                    help="GitHub Pages on a private repo needs a paid plan")
    ap.add_argument("--description",
                    default="An open rating system for pool. How would you do "
                            "against the ghost?")
    ap.add_argument("--old-email", default="",
                    help="address to rewrite from; defaults to your git config")
    ap.add_argument("--keep-email", action="store_true",
                    help="leave the existing author email in the public history")
    args = ap.parse_args()

    # 1. auth
    if subprocess.run([GH, "auth", "status"], cwd=ROOT,
                      capture_output=True).returncode:
        print("Not signed in to GitHub.\n\n"
              "  Run this yourself, then re-run this script:\n\n"
              "      gh auth login\n", file=sys.stderr)
        return 1

    me = gh_json("user")
    login, uid = me["login"], me["id"]
    noreply = f"{uid}+{login}@users.noreply.github.com"
    print(f"signed in as {login} (id {uid})")

    # 2. keep the personal address out of a public history
    old_email = args.old_email or current_git_email()
    if not args.keep_email and old_email:
        authors = run(["git", "log", "--format=%ae"]).splitlines()
        if old_email in authors:
            print(f"rewriting {authors.count(old_email)} commits to {noreply}")
            env_filter = (
                f'if [ "$GIT_AUTHOR_EMAIL" = "{old_email}" ]; then '
                f'export GIT_AUTHOR_EMAIL="{noreply}"; fi; '
                f'if [ "$GIT_COMMITTER_EMAIL" = "{old_email}" ]; then '
                f'export GIT_COMMITTER_EMAIL="{noreply}"; fi'
            )
            run(["git", "filter-branch", "-f", "--env-filter", env_filter, "--", "--all"],
                env={"FILTER_BRANCH_SQUELCH_WARNING": "1", **_env()})
        else:
            print("author emails already clean")
        run(["git", "config", "user.email", noreply])
        run(["git", "config", "user.name", login])

    # 3. main, not master
    if run(["git", "rev-parse", "--abbrev-ref", "HEAD"]) != "main":
        run(["git", "branch", "-M", "main"])
        print("branch renamed to main")

    # 4. create and push
    full = f"{login}/{args.name}"
    exists = subprocess.run([GH, "repo", "view", full], cwd=ROOT,
                            capture_output=True).returncode == 0
    if not exists:
        run(["gh", "repo", "create", args.name,
             "--private" if args.private else "--public",
             "--description", args.description,
             "--source", ".", "--remote", "origin"])
        print(f"created {full}")
    elif not run(["git", "remote"]):
        run(["git", "remote", "add", "origin", f"https://github.com/{full}.git"])

    run(["git", "push", "-u", "origin", "main", "--force-with-lease"], capture=False)
    print(f"pushed to https://github.com/{full}")

    # 5. Pages on docs/
    pages = subprocess.run([GH, "api", f"repos/{full}/pages"], cwd=ROOT,
                           capture_output=True)
    if pages.returncode:
        run(["gh", "api", "-X", "POST", f"repos/{full}/pages",
             "-f", "source[branch]=main", "-f", "source[path]=/docs"])
        print("GitHub Pages enabled on docs/")
    else:
        print("GitHub Pages already enabled")

    print(f"\n  repo:  https://github.com/{full}")
    print(f"  site:  https://{login}.github.io/{args.name}/")
    print("\n  Pages takes a minute or two to build the first time.")
    return 0


def _env():
    return dict(os.environ)


if __name__ == "__main__":
    sys.exit(main())
