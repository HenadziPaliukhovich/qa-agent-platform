import os

import psycopg

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://qa:qa@127.0.0.1:5432/qa_agent")


def get_conn():
    return psycopg.connect(DATABASE_URL)
