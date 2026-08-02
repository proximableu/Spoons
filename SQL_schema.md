Yes, absolutely! To write any query or script that extracts statistics, you need to know the exact **table names**, **column names**, **data types**, and **relationships** (foreign keys).

Since we built `spooner.py` using SQLAlchemy, SQLite manages two primary tables: `log_sessions` and `energy_events`.

---

## `spooner.db` Database Schema Reference

### 1. Table: `log_sessions`

Stores high-level session snapshots (balance, debt, and timestamp).

| Column Name | SQL Type | Key | Description |
| --- | --- | --- | --- |
| `session_id` | `TEXT` | **PRIMARY KEY** | UUID string identifying the logging session. |
| `timestamp` | `INTEGER` |  | Unix timestamp (seconds since epoch) when logged. |
| `spoons_balance_after` | `FLOAT` |  | Remaining spoons after processing all events in this session. |
| `debt_balance_after` | `FLOAT` |  | Accumulated spoon debt at the end of this session. |
| `effective_capacity_snapshot` | `FLOAT` |  | Starting capacity for that day ($12.0 + \text{modifier} - \text{prior debt}$). |

---

### 2. Table: `energy_events`

Stores granular tasks, activities, emotional taxes, and recovery blocks linked to a session.

| Column Name | SQL Type | Key | Description |
| --- | --- | --- | --- |
| `event_id` | `TEXT` | **PRIMARY KEY** | UUID string identifying the specific event. |
| `session_id` | `TEXT` | **FOREIGN KEY** | References `log_sessions.session_id`. |
| `task_name` | `TEXT` |  | Raw or cleaned name of the task/event. |
| `category` | `TEXT` |  | Category key (e.g., `work`, `chore`, `autistic`, `recovery`). |
| `base_cost` | `FLOAT` |  | Unmodified base cost from `spoon_config.yaml`. |
| `friction_modifiers` | `TEXT` |  | JSON string of applied modifiers, e.g., `{"special_interest_flow": 0.7}`. |
| `calculated_cost` | `FLOAT` |  | Final cost applied. **Positive** = expenditure (e.g., `1.0`), **Negative** = recovery (e.g., `-1.5`). |

---

## Raw SQL DDL (For direct SQL / Pandas queries)

If you are querying `spooner.db` directly using Python (`sqlite3`, `pandas`), SQLite created these tables using the following definitions:

```sql
CREATE TABLE log_sessions (
    session_id TEXT NOT NULL PRIMARY KEY,
    timestamp INTEGER NOT NULL,
    spoons_balance_after FLOAT NOT NULL,
    debt_balance_after FLOAT DEFAULT 0.0,
    effective_capacity_snapshot FLOAT NOT NULL
);

CREATE TABLE energy_events (
    event_id TEXT NOT NULL PRIMARY KEY,
    session_id TEXT,
    task_name TEXT NOT NULL,
    category TEXT NOT NULL,
    base_cost FLOAT NOT NULL,
    friction_modifiers TEXT,
    calculated_cost FLOAT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES log_sessions (session_id)
);

```

---

## Useful Query Examples for Analytics Scripts

### Example A: Total Spoons Spent vs. Recovered per Category

```sql
SELECT 
    category,
    COUNT(*) AS total_occurrences,
    ROUND(SUM(CASE WHEN calculated_cost > 0 THEN calculated_cost ELSE 0 END), 2) AS total_spoons_spent,
    ROUND(SUM(CASE WHEN calculated_cost < 0 THEN ABS(calculated_cost) ELSE 0 END), 2) AS total_spoons_recovered
FROM energy_events
GROUP BY category
ORDER BY total_spoons_spent DESC;

```

### Example B: Average Ending Balance by Day of Week

```sql
SELECT 
    CASE strftime('%w', datetime(timestamp, 'unixepoch'))
        WHEN '0' THEN 'Sunday'
        WHEN '1' THEN 'Monday'
        WHEN '2' THEN 'Tuesday'
        WHEN '3' THEN 'Wednesday'
        WHEN '4' THEN 'Thursday'
        WHEN '5' THEN 'Friday'
        WHEN '6' THEN 'Saturday'
    END AS day_of_week,
    ROUND(AVG(spoons_balance_after), 2) AS avg_ending_spoons,
    ROUND(AVG(debt_balance_after), 2) AS avg_debt
FROM log_sessions
GROUP BY day_of_week
ORDER BY strftime('%w', datetime(timestamp, 'unixepoch'));

```

### Example C: Most Frequent Friction Modifiers Triggered

*(Since `friction_modifiers` is stored as JSON string like `{"high_stress": 1.3}`, you can search across them using SQLite's `json_each` or `LIKE` operator)*:

```sql
SELECT 
    task_name,
    category,
    calculated_cost,
    friction_modifiers
FROM energy_events
WHERE friction_modifiers IS NOT NULL AND friction_modifiers != '{}';

```