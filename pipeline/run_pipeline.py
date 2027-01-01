"""Run the whole project, one stage after another.

What is already downloaded or computed (raw files, severity rasters) is reused.

Run: pixi run pipeline                 # every stage
     pixi run pipeline --from fires    # from one stage to the end
"""

import argparse
import logging
import sys
import time

from pipeline.stages import STAGES

log = logging.getLogger("pipeline")


def run(first: str) -> None:
    """Run the stages in order from `first`; stop at the first one that fails."""
    names = [stage.__name__ for stage in STAGES]
    for i in range(names.index(first), len(STAGES)):
        log.info("===== %d/%d %s", i + 1, len(STAGES), names[i])
        t0 = time.time()
        try:
            STAGES[i]()
        except Exception as e:
            # Missing requirements are not a bug: show the instructions without traceback
            log.error("Stage '%s' failed: %s", names[i], e, exc_info=names[i] != "requirements")
            log.error("Once it is solved, continue with: pixi run pipeline --from %s", names[i])
            sys.exit(1)
        log.info("===== %s done in %.1f min", names[i], (time.time() - t0) / 60)
    log.info("Pipeline finished")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("rasterio").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="first", default=STAGES[0].__name__,
                        choices=[stage.__name__ for stage in STAGES], help="first stage to run")
    run(parser.parse_args().first)
