#!/bin/bash
# Trading — Market Close (2:55pm CT weekdays)
set -e
cd ~/data-pipeline
source .venv/bin/activate
PIPELINE_SESSION=close python ingest.py --session close
