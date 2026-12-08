// The kinds some active rule restricts (forbid, ask first, do first) for every
// file, with every narrower kind under them: an unknown command named after one
// of these is asked about. Rules narrowed to some files are left to the path checks.
MATCH (k:ActionKind)-[:KIND_OF*0..20]->(:ActionKind)<-[:GOVERNS]-(r:Rule {status: 'active'})
WHERE r.effect IN ['forbid', 'ask_first', 'require_first'] AND NOT EXISTS { (r)-[:ONLY_FOR]->(:ResourceKind) }
RETURN DISTINCT k.id AS id
ORDER BY id
