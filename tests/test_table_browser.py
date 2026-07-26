import pytest
import pandas as pd
from query_desk.tools.sql_executor import SQLExecutor

def test_paginated_rows_local_duckdb(tmp_path):
    executor = SQLExecutor()
    db_path = str(tmp_path / "test_paginated.duckdb")
    executor.register_engine("test_db", f"duckdb:///{db_path}", "duckdb")
    
    engine = executor.get_engine("test_db")
    df_src = pd.DataFrame({
        "id": range(1, 101),
        "name": [f"Item_{i}" for i in range(1, 101)],
        "category": ["A" if i % 2 == 0 else "B" for i in range(1, 101)]
    })
    
    with engine.connect() as conn:
        df_src.to_sql("items", conn, if_exists="replace", index=False)
        
    res = executor.get_paginated_rows(
        conn_name="test_db",
        table_name="items",
        page=1,
        page_size=25
    )
    
    assert res["total_rows"] == 100
    assert res["total_pages"] == 4
    assert len(res["df"]) == 25
    assert res["df"]["id"].tolist()[0] == 1
    
    res_p2 = executor.get_paginated_rows(
        conn_name="test_db",
        table_name="items",
        page=2,
        page_size=25
    )
    assert res_p2["df"]["id"].tolist()[0] == 26
