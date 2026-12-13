"""Interface of a stream component that is not linked in yet (Apt, FNG). Receives what every component receives:
the Game, the GameFolder and the vault data (attribute bins). The real tool replaces open() later."""


class PlaceholderComponent(object):
    kind = "placeholder"

    def __init__(self, key, title, source, description):
        self.key, self.title, self.source, self.description = key, title, source, description

    def open(self, game_folder, vault=None):
        """game_folder: common.game.folder.GameFolder (or None when no folder is set); vault: common.vlt Database or None."""
        raise NotImplementedError("%s is not linked yet. It will come from %s and receive the game, the game folder and the "
                                  "vault data." % (self.title, self.source))
