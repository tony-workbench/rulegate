UNWIND $rows AS row MERGE (s:Source {id: row.id}) SET s.file = row.file, s.author = row.author
