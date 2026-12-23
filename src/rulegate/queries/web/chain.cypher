// The kind chain from what an action is up to the most general kind, and the
// scope chain from where it happens up to the outermost scope.
MATCH pk = SHORTEST 1 (:ActionKind {id: $kind})-[:KIND_OF]->{0,20}(top:ActionKind)
WHERE NOT EXISTS { (top)-[:KIND_OF]->(:ActionKind) }
MATCH ps = SHORTEST 1 (:Scope {id: $scope})-[:INSIDE]->{0,20}(outer:Scope)
WHERE NOT EXISTS { (outer)-[:INSIDE]->(:Scope) }
RETURN [n IN nodes(pk) | n.id] AS kinds, [n IN nodes(ps) | n.id] AS scopes
