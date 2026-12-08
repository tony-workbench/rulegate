// One action into the session's history: what it is (IS), the innermost scope that holds its
// target (ON), and its target in the path tree (AT; gate/place made it). The target string stays too.
// `scratch` marks a change of build output, a cache or a tool's log, which changes no code (gate/stale).
// `names_nothing` marks a required step (a backup) run with no files named, which counts for no file.
// `piped` marks an action whose exit code output-only commands after it hide (`pytest | tail -3`).
MERGE (s:Session {id: $session})
WITH s
OPTIONAL MATCH (s)-[:DID]->(prev:Action)
WITH s, coalesce(max(prev.seq), 0) + 1 AS seq
MATCH (at:Path {path: $target})
CREATE (s)-[:DID]->(a:Action {seq: seq, call: $call, step: $step, part: $part, target: $target, verdict: $verdict, created: $created,
                           sure: $sure, done: false, text: $text, clean: $clean, leaves: $leaves, scratch: $scratch,
                           names_nothing: $names_nothing, piped: $piped,
                           at: datetime()})
CREATE (a)-[:AT]->(at)
WITH a
OPTIONAL MATCH (k:ActionKind {id: $kind})
FOREACH (_ IN CASE WHEN k IS NULL THEN [] ELSE [1] END | CREATE (a)-[:IS]->(k))
WITH a
OPTIONAL MATCH (scope:Scope {id: $scope})
FOREACH (_ IN CASE WHEN scope IS NULL THEN [] ELSE [1] END | CREATE (a)-[:ON]->(scope))
WITH a
UNWIND $rules AS rid
MATCH (r:Rule {id: rid})
CREATE (a)-[:DECIDED_BY]->(r)
