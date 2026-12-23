#!/usr/bin/env bash
# Copy a Rulegate rule graph into Neo4j with `relate push`.
#
#   scripts/push_to_neo4j.sh ENV_FILE [STORE]
#
# ENV_FILE holds NEO4J_URI (the HTTP Query API, such as http://localhost:7474), NEO4J_USERNAME,
# NEO4J_PASSWORD and optionally NEO4J_DATABASE. Keep it outside the repository.
# STORE defaults to examples/orchard/store.rl.
#
# A local Neo4j to push into (Neo4j 2025 or later; Neo4j 5 refuses the request format push sends):
#
#   docker run -d --name rulegate-neo4j -p 127.0.0.1:7474:7474 -p 127.0.0.1:7687:7687 \
#     --env-file neo4j-auth.env neo4j:latest      # neo4j-auth.env: NEO4J_AUTH=neo4j/<password>
#
# Pushing again is safe: nodes merge on their id, relationships on their two ends.
set -euo pipefail
case "${1:-}" in -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;; esac

env_file=${1:?usage: scripts/push_to_neo4j.sh ENV_FILE [STORE]}
store=${2:-examples/orchard/store.rl}
export RELATE_TELEMETRY=off

[ -f "$env_file" ] || { echo "no env file at $env_file" >&2; exit 1; }
[ -e "$store" ] || { echo "no store at $store" >&2; exit 1; }

# Push from a copy, so the store in the repository is never opened for writing.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R "$store" "$work/store.rl"

echo "1. Plan (sends nothing):"
relate push --to "$env_file" --merge-key Meta:id -d "$work/store.rl" --dry-run | grep -v ': UNWIND'

echo "2. Push:"
relate push --to "$env_file" --merge-key Meta:id -d "$work/store.rl"

echo "3. Open Neo4j Browser (http://localhost:7474 for the container above) and run:"
echo "   MATCH p=(:Rule {id: 'backup-before-delete'})-[]-() RETURN p"
