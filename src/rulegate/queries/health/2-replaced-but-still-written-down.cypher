// name: replaced but still written down
// advice: This rule was replaced, but its text is still in the file. Agents that read the file will still follow it.
MATCH (new:Rule {status: 'active'})-[:SUPERSEDES]->(old:Rule {status: 'active'})-[:STATED_IN]->(src:Source)
RETURN old.id AS rule, new.id AS other, src.file + ':' + toString(old.line) AS at
ORDER BY rule
