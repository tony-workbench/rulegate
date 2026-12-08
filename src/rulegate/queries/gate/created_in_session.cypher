// An action of this session that created the target or a folder holding it, and ran: a walk up
// the path tree from the target (or the nearest folder above it with a :Path node; see
// prerequisite_done) to the created path.
UNWIND $chain AS folder
MATCH (start:Path {path: folder})
WITH start ORDER BY size(start.path) DESC LIMIT 1
MATCH (start)-[:INSIDE*0..64]->(:Path)<-[:AT]-(a:Action {created: true})<-[:DID]-(:Session {id: $session})
WHERE a.verdict = 'allow' OR a.ran = true
RETURN count(a) > 0 AS yes
