"""
LLM-judged evaluation of the assistant's answers (change deepeval-ai-evaluation).

Runs a versioned dataset through the same pipeline as /answer, scores each
answer with DeepEval metrics judged by a low-cost Gemini model, and stores runs
in Supabase for the admin "AI Evaluation" page. DeepEval is imported only when a
run starts; importing this package, or the app, never imports it.
"""
