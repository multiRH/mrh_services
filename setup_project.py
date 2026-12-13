"""Initialize a uv project, push it to GitHub and start Claude Code with /init.

Installs the dependencies and, optionally, Claude Code plugins.

Preliminary:
    Create the local project folder first, then run this script from inside it.
    Create the repository in github.com first, then copy the remote URL (HTTPS or SSH)
    to pass to this script.

Usage:
    python setup_project.py <remote-url>

Examples:
    python setup_project.py https://github.com/farevalon/research_bot.git
    python setup_project.py git@github.com:farevalon/research_bot.git
"""

import shutil
import subprocess
import sys

DEPENDENCIES = [
    "dotenv",
    "pandas",
    "matplotlib",
    "plotly",
    "pypdf",
    "python-docx",
    "reportlab",
    "requests",
    "streamlit",
]

# (marketplace source, plugin id)
CLAUDE_PLUGINS = [
    ("OpenRouterTeam/skills", "openrouter@openrouter"),
    ("langchain-ai/langchain-skills", "langchain-skills@langchain-skills"),
]


def run(*command: str, check: bool = True) -> bool:
    """Run a command, echoing it first; exit if it fails (unless check=False).

    Returns True if the command succeeded.
    """
    print(f"\n> {' '.join(command)}", flush=True)
    # Resolve the executable so Windows wrappers like claude.cmd are found.
    executable = shutil.which(command[0])
    if executable is None:
        sys.exit(f"Command not found: {command[0]}")
    result = subprocess.run([executable, *command[1:]])
    if result.returncode != 0:
        message = f"Command failed (exit code {result.returncode}): {' '.join(command)}"
        if check:
            sys.exit(message)
        print(f"Warning: {message} - continuing.")
        return False
    return True


def main() -> None:
    """Run the set-up steps for the remote URL given on the command line."""
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    remote_url = sys.argv[1]

    # --- 1. Install everything (nothing is committed until all of it succeeds) ---
    # `uv init` also creates the git repo (its default is --vcs git).
    run("uv", "init")

    # `uv add` updates pyproject.toml and uv.lock and installs into .venv,
    # so a separate `uv sync` is not needed.
    run("uv", "add", *DEPENDENCIES)

    # Streamlit agent skills in project mode (the default; --global would install
    # user-wide instead). Symlinks .claude/skills/ and .agents/skills/ to the
    # skills bundled with the installed Streamlit. --yes skips the prompt.
    run("uv", "run", "streamlit", "skills", "--yes", check=False)

    # Claude Code plugins (project scope -> .claude/settings.json).
    # Non-fatal: these fail harmlessly if the marketplace/plugin is already installed.
    # Uncomment for LLM agents, but not needed for Claude Code itself.
    # for marketplace, plugin in CLAUDE_PLUGINS:
    #     run(
    #         "claude", "plugin", "marketplace", "add", marketplace,
    #         "--scope", "project", check=False,
    #     )
    #     run("claude", "plugin", "install", plugin, "--scope", "project", check=False)

    # --- 2. Commit everything at once ---
    run("git", "init")
    run("git", "config", "advice.useCoreFSMonitorConfig", "false")
    run("git", "add", ".")
    run("git", "commit", "-m", "Initial project setup")

    # --- 3. Push to GitHub ---
    # Non-fatal: if the push fails (remote not empty, auth), still start Claude.
    run("git", "remote", "add", "origin", remote_url)
    run("git", "branch", "-M", "main")
    if run("git", "push", "-u", "origin", "main", check=False):
        print(f"\nProject pushed to {remote_url}")
    else:
        print("\nPush failed - fix the remote, then run: git push -u origin main")

    # --- 4. Start Claude Code and run /init ---
    # /init writes CLAUDE.md after the commit above, so commit it afterwards.
    print(
        "\nAfter /init finishes, commit CLAUDE.md:"
        '\n  git add CLAUDE.md && git commit -m "Add CLAUDE.md" && git push'
    )
    run("claude", "/init")


if __name__ == "__main__":
    main()
