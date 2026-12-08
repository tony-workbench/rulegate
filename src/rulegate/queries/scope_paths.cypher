// The folders that have scopes of their own, below the repository itself.
MATCH (s:Scope) WHERE s.path IS NOT NULL AND s.path <> '' AND NOT s.path STARTS WITH '/'
RETURN s.path AS path ORDER BY path
