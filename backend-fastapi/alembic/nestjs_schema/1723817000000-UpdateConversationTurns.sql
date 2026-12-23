-- NestJS TypeORM migration UpdateConversationTurns1723817000000 (backend commit bd54f35): the SQL its up() runs, in order.
-- @@ statement @@
      ALTER TABLE conversation_turns ADD COLUMN "status" VARCHAR(50) NOT NULL DEFAULT 'PROCESSING';
      ALTER TABLE conversation_turns ADD COLUMN "idempotencyKey" VARCHAR(255);
      ALTER TABLE conversation_turns ADD COLUMN "conversationRetentionGranted" BOOLEAN NOT NULL DEFAULT FALSE;
      ALTER TABLE conversation_turns ADD COLUMN "processingStartedAt" TIMESTAMP WITH TIME ZONE;
    
-- @@ statement @@
      CREATE INDEX "IDX_turns_idempotency" ON conversation_turns ("idempotencyKey");
    
-- @@ statement @@
      ALTER TABLE conversation_turns ADD CONSTRAINT "uq_session_turn" UNIQUE ("sessionId", "turnNumber");
    
-- @@ statement @@
      ALTER TABLE conversation_turns ADD CONSTRAINT "uq_session_idempotency" UNIQUE ("sessionId", "idempotencyKey");
    
