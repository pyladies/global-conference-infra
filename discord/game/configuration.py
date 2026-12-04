import logging
import re
import sys
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

_logger = logging.getLogger(f"bot.{__name__}")


def load_toml(path: Path) -> dict:
    """Load a TOML file, treating a bare `KEY =` (no value) as an empty string."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r'^(\s*[A-Za-z0-9_.-]+\s*=)[ \t]*(#.*)?$', r'\1 ""', text, flags=re.M)
    return tomllib.loads(text)


class Singleton(type):
    _instances = {}

    def __call__(cls, *args, **kwargs):
        if cls not in cls._instances:
            cls._instances[cls] = super(Singleton, cls).__call__(*args, **kwargs)
        return cls._instances[cls]


class Config(metaclass=Singleton):
    _CONFIG_DEFAULT = "config.toml"
    _CONFIG_LOCAL = "config.local.toml"

    def __init__(self):
        # Configuration file
        config = None
        self.BASE_PATH = Path(__file__).resolve().parent
        self.CONFIG_PATH = self._get_config_path(self.BASE_PATH)
        config = load_toml(self.CONFIG_PATH)

        if not config:
            _logger.critical("Error: Failed to load the config file at '%s'", self.CONFIG_PATH)
            sys.exit(-1)

        try:
            # Game
            self.GAME_CHANNEL_ID = config["game"]["CHANNEL_ID"]
            self.RANKING_CHANNEL_ID = config["game"]["RANKING_CHANNEL_ID"]

            # Pretix (optional: disabled if any value is missing or empty)
            pretix = config.get("pretix", {})
            self.PRETIX_URL = pretix.get("PRETIX_URL")
            self.PRETIX_TOKEN = pretix.get("PRETIX_TOKEN")
            self.DONATIONS_CHANNEL_ID = pretix.get("DONATIONS_CHANNEL_ID")
            self.PRETIX_ENABLED = all(
                v not in (None, "") for v in (self.PRETIX_URL, self.PRETIX_TOKEN, self.DONATIONS_CHANNEL_ID)
            )

        except KeyError:
            _logger.exception(
                "Error encountered while reading '%s'. Ensure that it contains the necessary"
                " configuration fields. If you are using a local override of the main configuration"
                " file, please compare the fields in it against the main `config.toml` file.",
                self.CONFIG_PATH,
            )
            sys.exit(-1)

    def _get_config_path(self, base_path: Path) -> Path:
        """Get the path to the relevant configuration file.

        To make local development easier, the committed configuration
        file used for production can be overridden by a local config
        file: If a local configuration file is present, it is used
        instead of the default configuration file.

        Note that the files are not merged: All keys need to be present
        in the local configuration file. One way of achieving this is to
        make a copy of the committed config file and editing the value
        you want to edit.

        The local config file is added to the `.gitignore`, which means
        is safe to create the file without having to worry about
        accidentally committing development configurations.

        :param base_path: The parent directory of the configuration file
        :return: A path to a configuration file. Note that this path is
          not guaranteed to exist: If the default configuration file is
          deleted and there is no local configuration file, the path
          points to a non-existing file
        """
        local_config = base_path / self._CONFIG_LOCAL
        return local_config if local_config.is_file() else base_path / self._CONFIG_DEFAULT
