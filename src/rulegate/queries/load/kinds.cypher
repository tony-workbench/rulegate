UNWIND $rows AS row
  MERGE (k:ActionKind {id: row.id})
  SET k.tools = coalesce(row.tools, []), k.commands = row.commands_json, k.target = row.target,
      k.description = row.description, k.changes = coalesce(row.changes, false), k.creates = coalesce(row.creates, false),
      k.removes = coalesce(row.removes, false), k.copies = coalesce(row.copies, false)
;
UNWIND $rows AS row
  WITH row WHERE row.parent IS NOT NULL
  MATCH (k:ActionKind {id: row.id})
  MERGE (p:ActionKind {id: row.parent})
  MERGE (k)-[:KIND_OF]->(p)
