"""Converted missions go to the 3DHeat library's own folder for the game."""

from heat3d_ext_il2.match_name import game_folder
from heat3d_ext_il2.recorder import merge
from heat3d_ext_il2.recorder.watch import default_out


def test_missions_go_to_the_librarys_folder_for_their_game(tmp_path, monkeypatch):
    monkeypatch.setenv("HEAT3D_LEVELS", str(tmp_path / "levels"))
    assert default_out() == tmp_path / "converted" / game_folder(merge.GAME)
    out = default_out()
    assert merge.game_out(out) == out
    assert merge.game_out(tmp_path / "elsewhere") == tmp_path / "elsewhere" / "il2"
