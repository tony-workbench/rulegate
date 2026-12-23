MATCH (k:ActionKind {id: $kind}) RETURN coalesce(k.creates, false) AS creates
