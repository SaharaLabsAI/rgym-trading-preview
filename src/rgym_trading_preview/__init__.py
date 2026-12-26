"""rgym-trading-preview: a content package for rgym.

rgym imports this module when it needs the package (a name under the prefix `trading`, a listing, a data lookup)
and reads the attributes its three entry points name (pyproject.toml):

    ENVS_DIR       the folder envs/ of the environments: <name>/env.yaml is the environment trading/<name>
    TASKS_DIR      the folder tasks/ of the tasks: <name>/task.yaml is the task trading/<name>
    DATASETS_DIR   the folder datasets/ that holds the data registry, registry.yaml; the manifests it names are
                   found under the package's folder (envs/<environment>/artifacts/)

Each is the absolute path of a folder inside this package, because rgym mounts the folders into containers and uses
them as image build contexts. The attributes are not named after the folders on purpose: Python can import a
folder of a package as a namespace package, and importing rgym_trading_preview.tasks would then replace an
attribute named `tasks` with that module, so that the entry point would give a module instead of a folder.

RGYM_VERSIONS is the range of rgym versions this package works with: rgym checks it when it loads the package and
refuses a version outside it, naming both. It is not a pip dependency.

This module imports only the standard library and runs nothing else: rgym imports it on the machine it runs on.
"""

from pathlib import Path

__version__ = "0.1.0"
RGYM_VERSIONS = ">=0.1.1,<0.2.0"

_HERE = Path(__file__).resolve().parent
ENVS_DIR = _HERE / "envs"
TASKS_DIR = _HERE / "tasks"
DATASETS_DIR = _HERE / "datasets"

__all__ = ["RGYM_VERSIONS", "ENVS_DIR", "TASKS_DIR", "DATASETS_DIR", "__version__"]
