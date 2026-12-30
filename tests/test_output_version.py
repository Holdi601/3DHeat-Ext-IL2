"""The extractors manager calls outputs of an older output format outdated, so its normal extract rewrites them."""

from heat3d_ext_il2.app.manifest import older
from heat3d_ext_il2.standalone_spec import SPEC


def test_older_outputs_are_outdated():
    # maps of 0.11.0 and before (no buildings, bridges or airfield buildings) are written again by the app's extract
    for g in SPEC.games:
        assert older("0.8.0", g.output_version), g.key
        assert older("0.11.0", g.output_version), g.key
        assert older("0.12.0", g.output_version), g.key  # buildings untextured, without their levels
        assert older("0.12.1", g.output_version), g.key  # bridges turned a quarter off their span
        assert older("0.12.2", g.output_version), g.key  # town blocks, houses and bridges on their side
        assert older("0.12.3", g.output_version), g.key  # no trees
        assert older("0.13.0", g.output_version), g.key  # forest tiles cut in cells, big maps thinned
        assert not older("0.13.1", g.output_version), g.key
