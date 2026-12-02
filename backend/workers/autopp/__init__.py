"""AutoPP — daily client-attracting social-post engine for Bolt Fusion Tech.

Ported from the standalone ``autoPP/`` project into EluInstnt. Text generation
flows through the shared ``workers.llm_client`` (so spend is tracked and the
monthly budget is respected); publishing, research and image rendering keep the
original logic but use the repo's async HTTP stack (httpx) and DB layer.
"""
