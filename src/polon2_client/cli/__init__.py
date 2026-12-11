"""``polon2`` command line tool (click + rich).

Read-only: every command that talks to POL-on sends GET requests only.
The token is stored in ``$XDG_CONFIG_HOME/polon2-client/token-<env>.json``
(default ``~/.config/polon2-client/``) with mode 0600. The tool never prints
tokens nor the password.
"""

from ._app import cli, main

__all__ = ["cli", "main"]
