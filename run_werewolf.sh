#!/bin/bash
#runs the werewolf agent and appends everything to logs/games.txt
#usage: bash run_werewolf.sh   (or: bash run_werewolf.sh examples.llm_agent)
mkdir -p logs
echo "" >> logs/games.txt
echo "==================== SESSION $(date '+%Y-%m-%d %H:%M') ====================" >> logs/games.txt
#unbuffered so output shows up live in Terminal and the file
PYTHONUNBUFFERED=1 python -m agent --match --agent "${1:-agent.werewolf_agent}" 2>&1 | tee -a logs/games.txt
