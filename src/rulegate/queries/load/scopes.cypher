UNWIND $rows AS row MERGE (s:Scope {id: row.id}) SET s.path = row.path
;
UNWIND $rows AS row
  WITH row WHERE row.parent IS NOT NULL
  MATCH (s:Scope {id: row.id}), (p:Scope {id: row.parent})
  MERGE (s)-[:INSIDE]->(p)
