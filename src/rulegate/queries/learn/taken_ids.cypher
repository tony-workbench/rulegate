MATCH (n) WHERE n:Rule OR n:Incident OR n:Source RETURN n.id AS id
