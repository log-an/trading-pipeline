#!/bin/bash
# Trading — Market Open (8:25am CT weekdays)
set -e
cd ~/data-pipeline
source .venv/bin/activate
PIPELINE_SESSION=open python ingest.py --session open
