// Indexes for plain-word search (search.py). The full-text index on rule text is in the main schema.
CREATE FULLTEXT INDEX kind_text IF NOT EXISTS FOR (n:ActionKind) ON EACH [n.description]
;
CREATE VECTOR INDEX kind_vector IF NOT EXISTS FOR (n:ActionKind) ON (n.vector)
  OPTIONS {indexConfig: {`vector.dimensions`: 512, `vector.similarity_function`: 'cosine'}}
;
CREATE VECTOR INDEX rule_vector IF NOT EXISTS FOR (n:Rule) ON (n.vector)
  OPTIONS {indexConfig: {`vector.dimensions`: 512, `vector.similarity_function`: 'cosine'}}

;
// Vectors from the optional local model (meaning.py); empty when it is not installed.
CREATE VECTOR INDEX kind_meaning IF NOT EXISTS FOR (n:ActionKind) ON (n.meaning)
  OPTIONS {indexConfig: {`vector.dimensions`: 384, `vector.similarity_function`: 'cosine'}}
;
CREATE VECTOR INDEX rule_meaning IF NOT EXISTS FOR (n:Rule) ON (n.meaning)
  OPTIONS {indexConfig: {`vector.dimensions`: 384, `vector.similarity_function`: 'cosine'}}
