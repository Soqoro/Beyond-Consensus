"""Run the retained Experiment D cohort with the OpenAI planner."""
from pathlib import Path
import sys

ENTRY = Path(__file__).resolve()
sys.path.insert(0, str(ENTRY.parent))
import gemini as hosted
import openai_api

PLANNER = hosted.HostedPlanner('expanded-openai-three-benchmarks-v1', 'openai_luna', openai_api, ENTRY)

if __name__ == '__main__':
    hosted.main(PLANNER)
