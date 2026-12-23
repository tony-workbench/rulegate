// The rules to draw, with every edge that ties them to kinds, scopes and each other.
MATCH (r:Rule) WHERE r.id IN $rules
RETURN r.id AS id, r.effect AS effect, r.text AS text,
       [(r)-[:GOVERNS]->(k:ActionKind) | k.id] AS governs,
       [(r)-[:APPLIES_IN]->(s:Scope) | s.id] AS applies_in,
       [(r)-[:SUPERSEDES]->(x:Rule) | x.id] AS replaces,
       [(r)-[:EXCEPTION_TO]->(x:Rule) | x.id] AS exception_to,
       [(r)-[:REQUIRES]->(k:ActionKind) | k.id] AS requires,
       [(r)-[:ONLY_FOR]->(rk:ResourceKind) | rk.id] AS only_for,
       [(r)-[:BECAUSE_OF]->(i:Incident) | i.text] AS why
ORDER BY id
