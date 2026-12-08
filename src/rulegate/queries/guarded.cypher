// Rules that forbid a change, or require a step before it, in one folder or for one kind of file:
// an unknown command that names a path they reach is asked about. Rules for every file in the
// repository (or everywhere) are left out, or every unknown command would be asked about.
// `removes` says the rule is about deleting, which reaches what a folder holds.
MATCH (r:Rule {status: 'active'})-[:GOVERNS]->(g:ActionKind)-[:KIND_OF*0..20]->(:ActionKind {changes: true})
WHERE r.effect IN ['forbid', 'require_first']
  AND NOT EXISTS { (:Rule {status: 'active'})-[:SUPERSEDES]->(r) }
MATCH (r)-[:APPLIES_IN]->(s:Scope)
WITH r, s, g, [(r)-[:ONLY_FOR]->(rk:ResourceKind) | rk.id] AS only_for
WHERE size(only_for) > 0 OR (s.path IS NOT NULL AND s.path <> '' AND NOT s.path STARTS WITH '/')
RETURN DISTINCT r.id AS id, s.path AS path, only_for,
       EXISTS { (g)-[:KIND_OF*0..20]->(:ActionKind {removes: true}) } AS removes
ORDER BY id
