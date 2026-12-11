"""LibreLane step: insert the art macro GDS into the final chip GDS (before Density/DRC)."""
import os
from pathlib import Path
from typing import Tuple

from librelane.state import DesignFormat, State
from librelane.steps import Step
from librelane.steps.klayout import KLayoutStep
from librelane.steps.step import MetricsUpdate, ViewsUpdate

ROOT = Path(__file__).resolve().parent.parent
ART_GDS = ROOT / "ip/as16x_art/gds/as16x_art.gds"
SCRIPT = Path(__file__).resolve().parent / "insert_art.py"


@Step.factory.register()
class InsertArt(KLayoutStep):
    id = "Custom.InsertArt"
    name = "Insert Art Macro GDS"
    inputs = [DesignFormat.GDS]
    outputs = [DesignFormat.GDS]

    def run(self, state_in: State, **kwargs) -> Tuple[ViewsUpdate, MetricsUpdate]:
        kwargs, env = self.extract_env(kwargs)
        in_gds = state_in[DesignFormat.GDS]
        out_gds = os.path.join(self.step_dir, f"{self.config['DESIGN_NAME']}.{DesignFormat.GDS.extension}")
        if not ART_GDS.exists():
            raise FileNotFoundError(f"{ART_GDS} missing: run `make art` first")
        self.run_pya_script(
            ["python3", str(SCRIPT), "--input", os.path.abspath(in_gds),
             "--output", os.path.abspath(out_gds), "--art", str(ART_GDS)],
            env=env,
        )
        return {DesignFormat.GDS: Path(out_gds)}, {}
