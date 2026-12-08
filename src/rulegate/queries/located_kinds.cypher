// Kinds of action a rule forbids, asks about or wants a step before in one folder or for one kind of file, with the
// kinds under them: where such an action acts decides whether the rule reaches it. A command that changes to a
// folder Rulegate cannot work out asks before such an action its rules would otherwise let through.
MATCH (r:Rule {status: 'active'})-[:GOVERNS]->(g:ActionKind)
WHERE r.effect IN ['forbid', 'ask_first', 'require_first']
  AND NOT EXISTS { (:Rule {status: 'active'})-[:SUPERSEDES]->(r) }
MATCH (r)-[:APPLIES_IN]->(s:Scope)
WITH r, s, g, [(r)-[:ONLY_FOR]->(rk:ResourceKind) | rk.id] AS only_for
WHERE size(only_for) > 0 OR (s.path IS NOT NULL AND s.path <> '')
MATCH (k:ActionKind)-[:KIND_OF*0..20]->(g)
RETURN DISTINCT k.id AS id
