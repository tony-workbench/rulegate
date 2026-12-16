MATCH (r:Rule)-[e]->() WHERE r.id IN $rules
  AND type(e) IN ['APPLIES_IN', 'STATED_IN', 'GOVERNS', 'REQUIRES', 'ONLY_FOR', 'BECAUSE_OF', 'EXCEPTION_TO', 'SUPERSEDES', 'ONLY_TO']
  DELETE e
;
MATCH (k:ActionKind)-[e:KIND_OF]->() WHERE k.id IN $kinds DELETE e
;
MATCH (s:Scope)-[e:INSIDE]->() WHERE s.id IN $scopes DELETE e
