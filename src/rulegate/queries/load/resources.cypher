UNWIND $rows AS row MERGE (r:ResourceKind {id: row.id}) SET r.globs = row.globs
