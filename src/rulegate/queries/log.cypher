MATCH (s:Session)-[:DID]->(a:Action)-[:IS]->(k:ActionKind)
  WHERE $session IS NULL OR s.id = $session
  RETURN s.id AS session, a.seq AS seq, a.verdict AS verdict, k.id AS kind, a.target AS target,
  [(a)-[:DECIDED_BY]->(r:Rule) | r.id] AS rules
  ORDER BY session, seq
