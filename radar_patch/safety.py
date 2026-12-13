"""Guards for first live runs: cap Groq calls. Run the whole pipeline on a COPY of your DB with
TELEGRAM_* env vars unset; use notify_ok flags to see what WOULD have been sent."""
try:
    from .extract import BudgetExceeded
except ImportError:  # compatibility with the adapter's original flat imports
    from extract import BudgetExceeded

class BudgetedLLM:
    def __init__(self, llm, max_calls):
        self.llm, self.max_calls, self.calls = llm, max_calls, 0
    def __call__(self, prompt):
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"LLM call budget of {self.max_calls} reached")
        self.calls += 1
        return self.llm(prompt)
