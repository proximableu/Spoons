#!/usr/bin/env python3
"""
spooner.py - A session-based energy tracker using the 12 Spoon Theory.
Uses local LLM for semantic parsing and Python for deterministic state management.
"""

import argparse
import json
import math
import sys
import time
from datetime import datetime
from typing import List, Optional, Tuple
from uuid import uuid4

import ollama
import yaml
from pydantic import BaseModel, Field
from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

# --- Configuration & Constants ---
OLLAMA_HOST = "http://192.168.0.14:11434"
MODEL_NAME = "qwen3.6:35b"
DB_PATH = "spooner.db"
CONFIG_PATH = "spoon_config.yaml"

Base = declarative_base()

class Color:
    RESET   = "\033[0m"
    BOLD    = "\033[1m"
    DIM     = "\033[2m"
    RED     = "\033[91m"
    GREEN   = "\033[92m"
    YELLOW  = "\033[93m"
    BLUE    = "\033[94m"
    CYAN    = "\033[96m"

# --- Data Models (SQLAlchemy) ---

class LogSession(Base):
    """Represents a single logging interval (e.g., 'after work')."""
    __tablename__ = "log_sessions"

    session_id = Column(String, primary_key=True)
    timestamp = Column(Integer, nullable=False)  # Unix timestamp
    spoons_balance_after = Column(Float, nullable=False)
    debt_balance_after = Column(Float, default=0.0)
    effective_capacity_snapshot = Column(Float, nullable=False)

    events = relationship("EnergyEvent", back_populates="session")


class EnergyEvent(Base):
    """Granular breakdown of tasks within a session."""
    __tablename__ = "energy_events"

    event_id = Column(String, primary_key=True)
    session_id = Column(String, ForeignKey("log_sessions.session_id"))
    task_name = Column(Text, nullable=False)
    category = Column(String, nullable=False)
    base_cost = Column(Float, nullable=False)
    friction_modifiers = Column(Text, nullable=True)  # JSON string
    calculated_cost = Column(Float, nullable=False)

    session = relationship("LogSession", back_populates="events")


# --- Pydantic Schemas for LLM Validation ---

class ExtractedTask(BaseModel):
    task_name: str
    category: str
    base_cost: float
    modifiers: dict[str, float] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    tasks: List[ExtractedTask]


# --- Core Logic Classes ---

class SpoonConfig:
    """Loads and manages the YAML configuration."""

    def __init__(self, path: str):
        with open(path, "r") as f:
            self.data = yaml.safe_load(f)

    def get_base_cost(self, category: str) -> float:
        return self.data.get("categories", {}).get(category, {}).get("base_cost", 2.0)

    def get_modifier_value(self, modifier_name: str) -> Optional[float]:
        """Returns modifier value if present in YAML config, otherwise None."""
        return self.data.get("friction_modifiers", {}).get(modifier_name, None)


class SpoonMathEngine:
    """Handles deterministic calculations for costs and state transitions."""

    @staticmethod
    def calculate_task_cost(base_cost: float, modifiers: dict[str, float], config: SpoonConfig) -> float:
        """
        Calculates final cost using float precision to preserve discounts (e.g., 3.0 * 0.7 = 2.1).
        """
        multiplier = 1.0
        for mod_name, mod_val in modifiers.items():
            config_val = config.get_modifier_value(mod_name)
            # Use config value if found; otherwise fallback to LLM's estimate
            multiplier *= config_val if config_val is not None else mod_val

        raw_cost = base_cost * multiplier

        if base_cost < 0:
            # Recovery tasks keep exact rounded value
            return round(raw_cost, 2)
        else:
            # Expenditure tasks round to 1 decimal place to prevent math.ceil from eating discounts
            return round(raw_cost, 1)

    @staticmethod
    def apply_deduction(
        current_spoons: float,
        cost: float,
        current_debt: float
    ) -> Tuple[float, float]:
        """
        Deducts spoons and handles overdraft logic.
        Returns (new_spoons, new_debt).
        """
        new_balance = current_spoons - cost

        if new_balance < 0:
            # Overdraft protocol: transfer deficit directly to debt, set balance to 0
            debt_increase = abs(new_balance)
            return 0.0, round(current_debt + debt_increase, 2)

        return round(new_balance, 2), round(current_debt, 2)

    @staticmethod
    def apply_recovery(
            current_spoons: float,
            recovery_value: float,
            current_debt: float,
            effective_capacity: float
    ) -> Tuple[float, float]:
        rec_amount = abs(recovery_value)
        cap = effective_capacity * 0.8

        # 1. Pay off debt first
        if current_debt > 0:
            if rec_amount <= current_debt:
                return current_spoons, round(current_debt - rec_amount, 2)
            else:
                rec_amount -= current_debt
                current_debt = 0.0

        # 2. Add remaining recovery (Never reduce balance if current_spoons is already > cap)
        if current_spoons >= cap:
            new_spoons = current_spoons
        else:
            new_spoons = min(current_spoons + rec_amount, cap)

        return round(new_spoons, 2), round(current_debt, 2)


class SpoonDatabase:
    """Manages SQLite persistence and date-based daily resets."""

    def __init__(self, db_path: str):
        self.engine = create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine)

    def get_last_state(self, day_modifier: float = 0.0) -> Tuple[float, float, float, bool]:
        """
        Retrieves the last known spoon balance and debt.
        Triggers a daily reset if the last session occurred on a previous date.

        Returns: (current_spoons, current_debt, effective_capacity, is_new_day)
        """
        db_session = self.SessionLocal()
        try:
            last_session = db_session.query(LogSession).order_by(
                LogSession.timestamp.desc()
            ).first()

            # 1. First time running the app
            if not last_session:
                effective_cap = max(0.0, 12.0 + day_modifier)
                return effective_cap, 0.0, effective_cap, True

            last_date = datetime.fromtimestamp(last_session.timestamp).date()
            today = datetime.now().date()

            # 2. New Calendar Day: Reset capacity incorporating day modifier and prior debt
            if today > last_date:
                prior_debt = last_session.debt_balance_after
                effective_cap = max(0.0, 12.0 + day_modifier - prior_debt)
                return effective_cap, prior_debt, effective_cap, True

            # 3. Same Calendar Day: Retain current balance and capacity
            current_spoons = last_session.spoons_balance_after
            current_debt = last_session.debt_balance_after
            effective_cap = last_session.effective_capacity_snapshot

            # Apply mid-day modifier adjustment if explicitly provided
            if day_modifier != 0.0:
                effective_cap = max(0.0, effective_cap + day_modifier)
                current_spoons = max(0.0, current_spoons + day_modifier)

            return current_spoons, current_debt, effective_cap, False
        finally:
            db_session.close()

    def save_session(self, session_data: dict, events_data: list[dict]) -> None:
        """Persists a new session and its events."""
        db_session = self.SessionLocal()
        try:
            new_session = LogSession(**session_data)
            db_session.add(new_session)
            db_session.flush()

            for event in events_data:
                event["session_id"] = new_session.session_id
                db_session.add(EnergyEvent(**event))

            db_session.commit()
        except Exception as e:
            db_session.rollback()
            raise e
        finally:
            db_session.close()

    def view_recent_logs(self, limit: int = 10) -> None:
        """Fetches and displays recent logging sessions with ANSI color coding."""
        db_session = self.SessionLocal()
        try:
            sessions = db_session.query(LogSession).order_by(
                LogSession.timestamp.desc()
            ).limit(limit).all()

            if not sessions:
                print(f"{Color.YELLOW}No historical logs found.{Color.RESET}")
                return

            for session in sessions:
                log_time = datetime.fromtimestamp(session.timestamp).strftime("%Y-%m-%d %H:%M:%S")

                # Colored Session Header
                print(
                    f"\n{Color.BOLD}{Color.CYAN}[SESSION {session.session_id[:8]}]{Color.RESET} {Color.DIM}{log_time}{Color.RESET}")

                # Dynamic colors for Balance (Green/Yellow/Red) and Debt (Red if > 0)
                bal_col = Color.GREEN if session.spoons_balance_after >= 4.0 else (
                    Color.YELLOW if session.spoons_balance_after > 0 else Color.RED)
                debt_col = Color.RED if session.debt_balance_after > 0.0 else Color.DIM

                print(
                    f"  Balance: {bal_col}{session.spoons_balance_after}{Color.RESET} | Debt: {debt_col}{session.debt_balance_after}{Color.RESET}")

                for event in session.events:
                    mods = json.loads(event.friction_modifiers) if event.friction_modifiers else {}

                    # Green for recovery (+), Red for expenditure (-)
                    if event.calculated_cost < 0:
                        cost_str = f"{Color.GREEN}+{abs(event.calculated_cost)}{Color.RESET}"
                    else:
                        cost_str = f"{Color.RED}-{event.calculated_cost}{Color.RESET}"

                    mod_str = f" {Color.DIM}(Mods: {mods}){Color.RESET}" if mods else ""
                    print(f"  - {event.task_name}: {cost_str} spoons{mod_str}")

        finally:
            db_session.close()


class OllamaClient:
    """Handles communication with the local LLM using structured output."""

    @staticmethod
    def extract_tasks(user_input: str, config_data: dict) -> List[ExtractedTask]:
        system_prompt = f"""
        You are an exhaustive semantic parser for a neurodivergent energy tracking system (12 Spoon Theory).
        Extract all distinct activities, mental states, and recovery events from user input into discrete tasks.

        AVAILABLE CATEGORIES & DESCRIPTIONS:
        {json.dumps(config_data['categories'], indent=2)}

        AVAILABLE FRICTION MODIFIERS:
        {json.dumps(config_data['friction_modifiers'], indent=2)}

        MATCHING RULES:
        1. CATEGORY SELECTION:
           - Match each event strictly to ONE of the category keys in the JSON above.
           - Use the category's `description` field to decide where an activity belongs.
           - Always pick the `base_cost` defined for that category in the JSON.

        2. SPECIAL INTERESTS vs. EMPLOYMENT WORK:
           - If a task is described as a "special interest", "hobby", or done purely for enjoyment during personal time, match it to 'recovery' or apply the 'special_interest_flow' modifier. Do NOT tag it as employment 'work'.

        3. MODIFIER MATCHING:
           - Look for environmental factors or emotional states in the text (e.g., loud noise, high stress, time pressure, masking) and include their keys in the `modifiers` object.

        4. UNPERFORMED TASKS:
           - Do NOT extract tasks the user explicitly stated they did NOT do (e.g., "did not have energy to clean"), unless they spent significant energy ruminating over it (in which case, log the rumination under 'autistic').

        User Input: "{user_input}"
        """

        try:
            client = ollama.Client(host=OLLAMA_HOST)

            response = client.chat(
                model=MODEL_NAME,
                messages=[{'role': 'user', 'content': system_prompt}],
                format=LLMResponse.model_json_schema(),
                options={'temperature': 0}
            )

            llm_response = LLMResponse.model_validate_json(response.message.content)
            return llm_response.tasks

        except Exception as e:
            print(f"Error communicating with LLM: {e}", file=sys.stderr)
            sys.exit(1)


# --- Main Execution Flow ---

def main() -> None:
    parser = argparse.ArgumentParser(description="Log daily energy expenditure or view history.")
    parser.add_argument("message", nargs="?", default=None, help="Description of your day's activities")
    parser.add_argument("--view", "-v", action="store_true", help="View last 10 log entries")
    parser.add_argument(
        "--modifier", "-m",
        type=float,
        default=0.0,
        help="Adjust daily starting capacity (e.g., -4 for illness/flare-up, +2 for high energy)"
    )
    args = parser.parse_args()

    # Route to viewer if flag is present
    if args.view:
        db = SpoonDatabase(DB_PATH)
        db.view_recent_logs()
        return

    # Require message for logging mode
    if not args.message:
        parser.print_help()
        sys.exit(1)

    # 1. Load Configuration
    config = SpoonConfig(CONFIG_PATH)

    # 2. Fetch Historical State (Includes automatic daily reset check)
    # Fetch Historical State (Includes automatic daily reset & day modifier)
    db = SpoonDatabase(DB_PATH)
    current_spoons, current_debt, effective_capacity, is_new_day = db.get_last_state(
        day_modifier=args.modifier
    )

    if is_new_day:
        print(f"{Color.BOLD}{Color.YELLOW}[NEW DAY RESET]{Color.RESET} Starting Capacity: {Color.BOLD}{effective_capacity}{Color.RESET} spoons "
            f"(Base 12.0 | Modifier: {args.modifier} | Prior Debt: {current_debt})")

    # 3. Semantic Extraction via LLM
    print(f"{Color.DIM}Analyzing input with local LLM...{Color.RESET}")
    extracted_tasks = OllamaClient.extract_tasks(args.message, config.data)

    if not extracted_tasks:
        print("No tasks detected in input.")
        return

    # 4. Deterministic Calculation & State Transition
    session_id = str(uuid4())
    effective_capacity = 12.0 - current_debt
    events_to_save = []

    for task in extracted_tasks:
        calculated_cost = SpoonMathEngine.calculate_task_cost(
            task.base_cost,
            task.modifiers,
            config
        )

        # Handle recovery vs expenditure
        if task.category == "recovery" or calculated_cost < 0:
            current_spoons, current_debt = SpoonMathEngine.apply_recovery(
                current_spoons,
                calculated_cost,
                current_debt,
                effective_capacity
            )
            cost_for_log = -abs(calculated_cost)
        else:
            current_spoons, current_debt = SpoonMathEngine.apply_deduction(
                current_spoons,
                calculated_cost,
                current_debt
            )
            cost_for_log = calculated_cost

        events_to_save.append({
            "event_id": str(uuid4()),
            "task_name": task.task_name,
            "category": task.category,
            "base_cost": task.base_cost,
            "friction_modifiers": json.dumps(task.modifiers),
            "calculated_cost": cost_for_log
        })

    # 5. Persist Results
    session_data = {
        "session_id": session_id,
        "timestamp": int(time.time()),
        "spoons_balance_after": current_spoons,
        "debt_balance_after": current_debt,
        "effective_capacity_snapshot": effective_capacity
    }

    db.save_session(session_data, events_to_save)

    # 6. Output Summary
    print(f"\n{Color.BOLD}{Color.GREEN}[SESSION LOGGED]{Color.RESET}")

    bal_col = Color.GREEN if current_spoons >= 4.0 else (Color.YELLOW if current_spoons > 0 else Color.RED)
    print(f"Remaining Spoons : {bal_col}{current_spoons}{Color.RESET}")

    if current_debt > 0:
        print(f"Spoon Debt       : {Color.RED}{current_debt}{Color.RESET}")


if __name__ == "__main__":
    main()