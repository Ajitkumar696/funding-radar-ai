try:
    from .extract import est_tokens
except ImportError:  # compatibility with the adapter's original flat imports
    from extract import est_tokens

def _tok(meta, prompt, completion):
    if isinstance(meta, dict):
        p = meta.get("prompt_tokens", meta.get("input_tokens"))
        c = meta.get("completion_tokens", meta.get("output_tokens"))
        if p is not None and c is not None: return p, c, p + c, 0
    p, c = est_tokens(prompt), est_tokens(completion)
    return p, c, p + c, 1   # estimated=1 when provider usage is missing

def record_usage(con, *, run_id, provider, url, model, prompt, completion, meta, outcome):
    p, c, t, est = _tok(meta, prompt, completion)
    con.execute("""INSERT INTO fr_llm_usage(run_id,provider,url,model,prompt_tokens,completion_tokens,
                   total_tokens,estimated,outcome) VALUES(?,?,?,?,?,?,?,?,?)""",
                (run_id, provider, url, model, p, c, t, est, outcome))
    con.commit()
