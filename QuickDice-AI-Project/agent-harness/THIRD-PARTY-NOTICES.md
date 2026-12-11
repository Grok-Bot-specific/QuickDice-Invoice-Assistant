# Isolated experiment dependencies and provenance

- CLI-Anything: HKUDS/CLI-Anything, commit
  `34f519533bc175d2fe287ab8316b0dd99bb9cc43`, Apache-2.0. Official
  `repl_skin.py` copied unchanged; license retained as LICENSE-CLI-ANYTHING.
  Official PowerShell installer and skill_generator.py executed only locally.
- Click 8.5.0, prompt_toolkit 3.0.53: command parsing / optional REPL.
- setuptools 84.2.1: local editable packaging.
- Jinja2 3.1.6 / MarkupSafe 3.0.4: official Skill generator.
- wcwidth 0.9.4: terminal-width dependency.

Exact installed package versions: requirements-lock.txt. Upstream distribution
license metadata: reports/DEPENDENCIES.json. These packages exist only in the
isolated `.experiments/cli-venv`, not the application's `.venv` or requirements.
The existing core dependencies are reused through a local .pth reference.

No change to the project's licensing. No public package/hub publication, no
private-source upload. Generated QuickDice adapter is project-specific code;
it is not claimed to be an official HKUDS implementation.
