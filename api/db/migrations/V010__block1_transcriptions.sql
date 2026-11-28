CREATE TABLE IF NOT EXISTS public.call_transcriptions (
    call_id VARCHAR(36) PRIMARY KEY REFERENCES public.calls(id) ON DELETE CASCADE,
    request_id VARCHAR(36) NOT NULL,
    mode VARCHAR(20) NOT NULL,
    left_role VARCHAR(20) NOT NULL,
    status VARCHAR(24) NOT NULL,
    payload JSON,
    error VARCHAR(600),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_call_transcriptions_request_id ON public.call_transcriptions (request_id);
CREATE INDEX IF NOT EXISTS ix_call_transcriptions_status ON public.call_transcriptions (status);
