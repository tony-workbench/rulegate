UNWIND $rows AS row MERGE (i:Incident {id: row.id}) SET i.text = row.text, i.on = date(row.on)
