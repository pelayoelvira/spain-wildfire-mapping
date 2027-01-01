"""Airflow DAG of the project: one task per stage of `stages.py`.

It runs the same functions as `run_pipeline.py`. Each task waits only for the stages
whose files it reads. The tasks do not send data to each other (no XCom): they read
and write files, whose paths are in `src/config.py`.

Run: pixi run airflow, then open http://localhost:8080
"""

from datetime import timedelta

from airflow.sdk import dag, task

from pipeline.stages import STAGES

# Stage: stages whose files it reads
DEPENDENCIES = {
    "boundaries": ["requirements"],
    "effis": ["requirements"],
    "firms": ["requirements"],
    "cadastres": ["boundaries", "effis"],  # only the municipalities near a fire
    "overture": ["boundaries", "effis"],  # only the buildings near a fire
    "fires": ["boundaries", "effis"],
    "hotspots": ["fires", "firms"],
    "buildings": ["cadastres", "overture"],
    "exposure": ["fires", "buildings"],
    "severity": ["fires", "hotspots"],  # the hotspots adjust the dates of the images
    "results": ["hotspots", "exposure", "severity"],
    "publication": ["results"],
}

# Stages that download data, where a failure may be a short network cut: one retry.
# In the others the same data would give the same error.
DOWNLOADS = {"effis", "firms", "cadastres", "overture", "severity"}
RETRY = {"retries": 1, "retry_delay": timedelta(minutes=5)}


@dag(
    description="Wildfire data integration in Spain (2017-2025)",
    schedule=None,  # started by hand: the period is closed
    catchup=False,
    max_active_runs=1,  # two runs at once would write the same files
    max_active_tasks=1,  # one task at a time, to save memory
    tags=["wildfires", "spain", "geospatial"],
)
def wildfires_spain():
    tasks = {}
    for stage in STAGES:
        name = stage.__name__
        options = RETRY if name in DOWNLOADS else {}
        tasks[name] = task(stage, task_id=name, **options)()
    for name, needed in DEPENDENCIES.items():
        [tasks[n] for n in needed] >> tasks[name]


wildfires_spain()
