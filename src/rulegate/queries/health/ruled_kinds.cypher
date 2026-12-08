// The kinds an active rule governs or requires first, with every narrower kind under them, and their
// command patterns (JSON): the kinds whose commands the vocabulary check in health.flag_only looks at.
MATCH (k:ActionKind)-[:KIND_OF*0..20]->(:ActionKind)<-[:GOVERNS|REQUIRES]-(r:Rule {status: 'active'})
RETURN DISTINCT k.id AS id, k.commands AS commands
ORDER BY id
