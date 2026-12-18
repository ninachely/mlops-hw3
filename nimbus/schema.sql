CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS knowledge(
  document_id text, version int, chunk_id int, scope text, tenant_id text,
  source_kind text, title text, body text, start_at int, current_version boolean,
  embedding vector(384), index_version text,
  PRIMARY KEY(document_id,version,chunk_id)
);
CREATE TABLE IF NOT EXISTS facts(
  id uuid PRIMARY KEY, run text, uid text, name text, value text, version int,
  deleted boolean DEFAULT false, UNIQUE(run,uid,name)
);
CREATE TABLE IF NOT EXISTS fact_index(
  id uuid REFERENCES facts, version int, embedding vector(384), PRIMARY KEY(id,version)
);
CREATE TABLE IF NOT EXISTS dialogs(
  run text, uid text, session text, PRIMARY KEY(run,uid,session)
);
CREATE TABLE IF NOT EXISTS requests(
  rid text PRIMARY KEY, run text, uid text, session text, idem text, payload jsonb,
  state text, config text, created timestamptz DEFAULT now(), result jsonb, trace jsonb,
  UNIQUE(run,uid,idem), FOREIGN KEY(run,uid,session) REFERENCES dialogs
);
CREATE UNIQUE INDEX IF NOT EXISTS busy ON requests(run,uid,session) WHERE state='running';
CREATE TABLE IF NOT EXISTS messages(
  rid text PRIMARY KEY REFERENCES requests, question text, answer text, memory_revision bigint
);
CREATE TABLE IF NOT EXISTS proposals(
  id text PRIMARY KEY, run text, uid text, session text, content jsonb,
  state text, ticket_id text, UNIQUE(run,uid,session,id)
);
CREATE TABLE IF NOT EXISTS confirmations(
  run text, uid text, idem text, proposal text REFERENCES proposals,
  PRIMARY KEY(run,uid,idem)
);
CREATE SCHEMA IF NOT EXISTS desk;
CREATE TABLE IF NOT EXISTS desk.accounts(tenant text PRIMARY KEY, data jsonb);
CREATE TABLE IF NOT EXISTS desk.statuses(service text, region text, data jsonb, PRIMARY KEY(service,region));
CREATE TABLE IF NOT EXISTS desk.tickets(
  run text, id text, uid text, tenant text, proposal text, data jsonb,
  PRIMARY KEY(run,id), UNIQUE(run,uid,proposal)
);
