MATCH (r:Rule) WHERE r.id IN $ids DETACH DELETE r
