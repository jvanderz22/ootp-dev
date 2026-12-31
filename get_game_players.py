import raw_store
from draft_class_files import _ctx
from models.game_players import GamePlayers


def get_game_players(ctx=None):
    return GamePlayers(list(raw_store.class_rows(_ctx(ctx).name)))
