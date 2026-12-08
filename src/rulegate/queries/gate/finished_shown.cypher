// A call ran and worked, and its output shows that the run whose exit code a pipe hid worked too
// (`pytest -q | tail -3` printing "12 passed"): that run, and what was assured for it, is done.
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})
WHERE a.piped = true
SET a.done = true
