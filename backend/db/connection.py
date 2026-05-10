"""
EluInstnt — Database Connection Manager
========================================
Handles async PostgreSQL connections using asyncpg.
Provides a connection pool that's shared across the app.

How it works:
- On app startup, we create a connection pool (reusable connections)
- On app shutdown, we close the pool gracefully
- Any route handler can grab a connection from the pool
"""

import json
import os
from typing import Optional

import asyncpg
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


async def _init_connection(conn: asyncpg.Connection) -> None:
    """
    Run on every new pooled connection. We register a JSONB codec so
    asyncpg returns real Python dicts/lists instead of raw JSON strings
    — otherwise columns like `website_analysis.problems` would be text
    at the Python layer and downstream code would have to json.loads()
    everywhere.
    """
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )
    await conn.set_type_codec(
        "json",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )

# Global connection pool — initialized on app startup
_pool: Optional[asyncpg.Pool] = None


async def get_pool() -> asyncpg.Pool:
    """
    Get the current connection pool.
    Raises an error if the pool hasn't been initialized yet
    (meaning the app hasn't started up properly).
    """
    global _pool
    if _pool is None:
        raise RuntimeError(
            "Database pool not initialized. "
            "Make sure init_db() was called on app startup."
        )
    return _pool


async def init_db() -> None:
    """
    Initialize the database connection pool.
    Called once when FastAPI starts up.
    
    asyncpg pool settings:
    - min_size=2: keep at least 2 connections ready
    - max_size=10: never open more than 10 connections
      (plenty for a local app, keeps RAM usage low on 8GB M2)
    """
    global _pool
    
    database_url = os.getenv("DATABASE_URL", "postgresql://postgres@localhost:5432/eluinstnt")
    
    print(f"[EluInstnt] Connecting to database...")
    
    _pool = await asyncpg.create_pool(
        database_url,
        min_size=2,      # Minimum connections in the pool
        max_size=10,      # Maximum connections (keeps RAM low)
        command_timeout=30,  # Timeout for queries (seconds)
        init=_init_connection,
    )
    
    # Quick test to make sure the connection actually works
    async with _pool.acquire() as conn:
        version = await conn.fetchval("SELECT version()")
        print(f"[EluInstnt] Database connected: {version[:60]}...")
    
    print("[EluInstnt] Database pool initialized successfully ✓")


async def close_db() -> None:
    """
    Close the database connection pool.
    Called when FastAPI shuts down.
    Always close pools cleanly to avoid orphaned connections.
    """
    global _pool
    if _pool:
        await _pool.close()
        _pool = None
        print("[EluInstnt] Database pool closed ✓")


async def fetch_all(query: str, *args):
    """
    Execute a SELECT query and return all rows as a list of dicts.
    
    Usage:
        leads = await fetch_all("SELECT * FROM leads WHERE country = $1", "UK")
    
    Args:
        query: SQL query with $1, $2, etc. placeholders
        *args: Values for the placeholders (prevents SQL injection)
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, *args)
        # Convert asyncpg Record objects to regular dicts
        return [dict(row) for row in rows]


async def fetch_one(query: str, *args):
    """
    Execute a SELECT query and return a single row as a dict.
    Returns None if no rows found.
    
    Usage:
        lead = await fetch_one("SELECT * FROM leads WHERE id = $1", 42)
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, *args)
        return dict(row) if row else None


async def execute(query: str, *args):
    """
    Execute an INSERT/UPDATE/DELETE query.
    Returns the status string (e.g., "INSERT 0 1").
    
    Usage:
        await execute(
            "INSERT INTO leads (business_name, city) VALUES ($1, $2)",
            "Joe's Plumbing", "London"
        )
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        return await conn.execute(query, *args)


async def execute_returning(query: str, *args):
    """
    Execute an INSERT/UPDATE query with RETURNING clause.
    Returns the returned row as a dict.
    
    Usage:
        new_lead = await execute_returning(
            "INSERT INTO leads (business_name) VALUES ($1) RETURNING *",
            "Joe's Plumbing"
        )
        print(new_lead["id"])  # The auto-generated ID
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, *args)
        return dict(row) if row else None
