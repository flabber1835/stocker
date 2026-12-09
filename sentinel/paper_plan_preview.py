"""Saved next-open intent for display/notification; never execution authority."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
import re

# A dated estimate survives the overnight wait. This is display authority only;
# the executor independently requires fresh broker evidence before any order.
MAX_OBSERVATION_AGE = timedelta(hours=26)


def quantity(value):
    if isinstance(value, bool):
        raise ValueError('boolean is not a planned quantity')
    result = Decimal(str(value))
    if not result.is_finite() or result < 0 or result.adjusted() > 18 or result.as_tuple().exponent < -30:
        raise ValueError('planned quantity is outside display bounds')
    return result


class OpeningEstimate(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    account_budget: Decimal
    limit_price: Decimal
    shares: Decimal

    @model_validator(mode='after')
    def coherent_sizing(self):
        from sentinel.execution.protected_limits import HEADROOM

        budget, limit, shares = map(quantity, (self.account_budget, self.limit_price, self.shares))
        if (limit == 0 or (shares == 0 and budget >= limit+HEADROOM)
                or (shares > 0 and Fraction(shares)*Fraction(limit)+Fraction(HEADROOM) > Fraction(budget))):
            raise ValueError('estimated opening shares differ from the protected budget')
        return self


def protected_estimate(budget, limit, shares):
    """Bound the display decimal without rounding up across a share threshold."""
    from sentinel.execution.numeric import exact_decimal

    precision = 10**24
    budget = exact_decimal(Fraction((Fraction(budget)*precision) // 1, precision))
    return OpeningEstimate(account_budget=budget,
                           limit_price=Decimal(limit), shares=quantity(shares))


class PlannedLeg(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    security_id: str = Field(min_length=1,max_length=100)
    ticker: str = Field(min_length=1,max_length=100)
    current_quantity: Decimal | None
    target_quantity: Decimal
    change_quantity: Decimal | None
    opening_dollars: Decimal | None = None
    purchase_notional: Decimal | None = None
    action: Literal['BUY','SELL','HOLD','SKIP','UNAVAILABLE']
    reason: Literal['BUDGET_BELOW_MINIMUM','REFERENCE_UNAVAILABLE','CORPORATE_ACTION_PENDING'] | None = None
    opening_estimate: OpeningEstimate | None = None

    @model_validator(mode='after')
    def bounded_values(self):
        for value in (self.current_quantity,self.target_quantity,self.opening_dollars,self.purchase_notional):
            if value is not None:
                quantity(value)
        if self.change_quantity is not None:
            quantity(self.change_quantity.copy_abs())
            if self.current_quantity is None or Fraction(self.change_quantity) != Fraction(self.target_quantity)-Fraction(self.current_quantity):
                raise ValueError('planned share delta is inconsistent')
        if self.purchase_notional is not None and (
                self.action != 'BUY' or self.opening_dollars is None
                or self.purchase_notional < 1 or self.purchase_notional > self.opening_dollars
                or self.change_quantity is not None):
            raise ValueError('planned dollar purchase is inconsistent')
        if self.opening_estimate is not None:
            if (self.purchase_notional is not None or self.opening_dollars is None or self.current_quantity != 0
                    or self.target_quantity != 0 or self.change_quantity is not None
                    or self.action != ('BUY' if self.opening_estimate.shares else 'SKIP')):
                raise ValueError('opening estimate differs from the saved intent')
        elif self.action == 'SKIP' and self.reason != 'BUDGET_BELOW_MINIMUM':
            raise ValueError('planned skip lacks opening sizing')
        return self


class PlanPreview(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    cycle_id: str = Field(min_length=1,max_length=100)
    plan_id: str = Field(min_length=1,max_length=100)
    decision_session: date
    effective_session: date
    execute_at: datetime
    created_at: datetime
    observation_at: datetime | None
    legs: list[PlannedLeg] = Field(max_length=100)
    execution_open_at: datetime | None = None
    buy_policy: Literal['MARKET_DAY_V1','FRACTIONAL_MARKET_DAY_V1'] | None = None

    @model_validator(mode='after')
    def coherent_dates(self):
        if self.effective_session <= self.decision_session:
            raise ValueError('planned effective session is not prospective')
        if any(value is not None and value.utcoffset() is None
               for value in (self.execute_at,self.created_at,self.observation_at,self.execution_open_at)):
            raise ValueError('paper plan timestamps must have timezones')
        if self.execution_open_at is not None and self.execution_open_at > self.execute_at:
            raise ValueError('paper plan open follows its execution')
        if len({leg.security_id for leg in self.legs}) != len(self.legs):
            raise ValueError('duplicate planned security')
        return self

    @property
    def buys(self):
        return sum(leg.action == 'BUY' for leg in self.legs)

    @property
    def skips(self):
        return sum(leg.action == 'SKIP' for leg in self.legs)

    @property
    def sells(self):
        return sum(leg.action == 'SELL' for leg in self.legs)

    @property
    def trades(self):
        return self.buys + self.sells


def project(*, plan, positions, observation_at, tickers, now):
    if positions is not None and (not isinstance(positions,dict) or len(positions)>100):
        raise ValueError('broker positions exceed display holdings bound')
    current = positions if observation_at is not None and timedelta(0) <= now-observation_at <= MAX_OBSERVATION_AGE else None
    return _project(plan=plan,positions=current,observation_at=observation_at,tickers=tickers)


def _project(*, plan, positions, observation_at, tickers, fractional_inputs=None, buy_policy=None):
    if not isinstance(plan['target_basket'],dict) or len(plan['target_basket'])>100:
        raise ValueError('paper plan exceeds display holdings bound')
    if positions is not None and (not isinstance(positions,dict) or len(positions)>100):
        raise ValueError('broker positions exceed display holdings bound')
    targets = {str(key):quantity(value) for key,value in plan['target_basket'].items()}
    if len(set(targets) | set(positions or {})) > 100:
        raise ValueError('paper plan exceeds display holdings bound')
    current = {str(key):quantity(value) for key,value in positions.items()} if positions is not None else None
    openings = {}
    if plan.get('opening_intents'):
        raw = plan['opening_intents']
        if (set(raw) != {'kind','plan_id','plan_fingerprint','intents'}
                or raw.get('kind') != 'plan-opening-intents/v1' or raw.get('plan_id') != plan['plan_id']
                or not isinstance(raw.get('plan_fingerprint'),str)
                or not re.fullmatch('[0-9a-f]{64}',raw['plan_fingerprint'])
                or plan.get('plan_fingerprint',raw['plan_fingerprint']) != raw['plan_fingerprint']
                or not isinstance(raw.get('intents'),list) or len(raw['intents']) > 100):
            raise ValueError('paper opening intent does not match the saved plan')
        slots = set()
        for item in raw['intents']:
            if (set(item) != {'security_id','slot_id','intended_dollars'}
                    or type(item['slot_id']) is not int or not 0 <= item['slot_id'] < 20):
                raise ValueError('paper opening intent shape is invalid')
            sid = item['security_id']
            dollars = quantity(item['intended_dollars'])
            if (not isinstance(sid, str) or sid in openings
                    or item['slot_id'] in slots or targets.get(sid) != 0 or dollars <= 0):
                raise ValueError('paper opening intent is contradictory')
            slots.add(item['slot_id'])
            openings[sid] = dollars
    purchases, blocked, pending_targets = {}, {}, {}
    if fractional_inputs is not None and current is not None:
        from sentinel.execution.fractional_sizing import allocate
        basis = fractional_inputs['held_share_targets']
        pending_targets = basis.get('pending_share_targets', {})
        equity = quantity(fractional_inputs['shadow_equity'])
        exposure = quantity(plan['target_exposure'])
        if equity <= 0 or exposure > 1:
            raise ValueError('fractional preview valuation is invalid')
        targets, purchases, blocked = allocate(raw_targets=targets,
            retained={sid:quantity(qty) for sid,qty in basis['targets'].items()},
            baseline={'holdings':current}, carry=basis.get('purchase_budgets',{}),
            prices={sid:quantity(price) for sid,price in fractional_inputs['marks'].items()
                    if quantity(price)>0}, intents=plan.get('opening_intents',{}).get('intents',[]),
            nav=quantity(plan['account_nav']), exposure=exposure, shadow_equity=equity,
            pending_targets=pending_targets)
    legs = []
    for sid in sorted(set(targets) | set(current or {})):
        if not sid.strip():
            raise ValueError('planned security identity is empty')
        target = targets.get(sid,Decimal(0))
        held = current.get(sid,Decimal(0)) if current is not None else None
        from sentinel.execution.numeric import exact_decimal
        delta = exact_decimal(Fraction(target)-Fraction(held)) if held is not None else None
        dollars = openings.get(sid)
        notional, reason = None, None
        action = ('UNAVAILABLE' if held is None or dollars and held != 0 else 'BUY' if dollars or delta > 0
                  else 'SELL' if delta < 0 else 'HOLD')
        if fractional_inputs is not None:
            dollars = None
            if sid in pending_targets:
                action, reason, delta = 'UNAVAILABLE', 'CORPORATE_ACTION_PENDING', None
            elif held is None or sid in blocked:
                action, reason = 'UNAVAILABLE', 'REFERENCE_UNAVAILABLE'
            elif sid in purchases:
                from sentinel.execution.fractional_sizing import cents
                from sentinel.execution.market_buy_policy import MARKET_BUY_HEADROOM
                dollars = quantity(purchases[sid]['budget'])
                amount = cents(max(Fraction(0), Fraction(dollars)-Fraction(MARKET_BUY_HEADROOM)))
                delta = None
                if amount < 1:
                    action, reason = 'SKIP', 'BUDGET_BELOW_MINIMUM'
                else:
                    action, notional = 'BUY', amount
            elif sid in openings:
                action, reason, dollars, delta = 'SKIP', 'BUDGET_BELOW_MINIMUM', Decimal(0), None
            else:
                action = 'SELL' if delta < 0 else 'BUY' if delta > 0 else 'HOLD'
        legs.append(PlannedLeg(security_id=sid,ticker=tickers.get(sid,sid),
            current_quantity=held,target_quantity=target,change_quantity=None if dollars else delta,
            opening_dollars=dollars,purchase_notional=notional,action=action,reason=reason))
    return PlanPreview(**{k:plan[k] for k in ('cycle_id','plan_id','decision_session',
        'effective_session','execute_at','created_at')},observation_at=observation_at,legs=legs,
        execution_open_at=plan.get('execution_open_at'),buy_policy=buy_policy)


def sizing_display_inputs(authority):
    """Small saved-policy projection, safe for the bounded display memo."""
    from sentinel.execution.market_buy_policy import FRACTIONAL_MODE, MARKET_MODE, MarketBuyPolicy
    policy = authority.get('market_buy_policy_sha256')
    if policy is None:
        return {}
    if policy == MarketBuyPolicy().fingerprint():
        return dict(buy_policy=MARKET_MODE)
    if policy != MarketBuyPolicy(fractional=True).fingerprint():
        raise ValueError('saved plan BUY policy is unknown')
    return dict(buy_policy=FRACTIONAL_MODE, fractional_inputs=dict(
        marks=authority['marks'], held_share_targets={
            'targets':authority['held_share_targets']['targets'],
            'purchase_budgets':authority['held_share_targets'].get('purchase_budgets',{}),
            **({'pending_share_targets': authority['held_share_targets']['pending_share_targets']}
               if 'pending_share_targets' in authority['held_share_targets'] else {})},
        shadow_equity=authority['shadow_state']['last_evidence']['wealth_core']['estimated_equity']))


def project_original_intent(plan, authority):
    """Dated original intent; it never asserts a fresh account observation."""
    if authority['plan_id'] != plan['plan_id'] or authority['plan_fingerprint'] != plan['plan_fingerprint']:
        raise ValueError('saved plan and sizing authority disagree')
    observation = authority['broker_observation']
    if (observation['completeness'] != 'COMPLETE'
            or observation['account_identity']['account_id'] != plan['broker_account_id']
            or observation['account_identity']['broker'] != plan['broker']):
        raise ValueError('original plan snapshot has wrong account authority')
    observed = observation['observed_at']
    if not isinstance(observed,datetime):
        observed = datetime.fromisoformat(observed)
    if observed.utcoffset() is None or not observed <= plan['created_at'] <= plan['execute_at']:
        raise ValueError('original plan snapshot clock is inconsistent')
    positions = {}
    tickers = dict(authority['tickers'])
    for item in observation['positions']:
        sid = item['instrument']['security_id']
        if sid in positions:
            raise ValueError('duplicate original position')
        positions[sid] = quantity(item['quantity'])
        if sid not in tickers:
            symbol = item['instrument'].get('symbol')
            if not isinstance(symbol,str) or not symbol.strip():
                raise ValueError('original position ticker is unavailable')
            tickers[sid] = symbol
    selected = dict(plan)
    openings = selected.get('opening_intents',[])
    if isinstance(openings,list):
        if openings:
            selected['opening_intents'] = dict(kind='plan-opening-intents/v1',plan_id=plan['plan_id'],
                plan_fingerprint=plan['plan_fingerprint'],intents=openings)
        else:
            selected.pop('opening_intents',None)
    elif not isinstance(openings,dict) or not openings:
        raise ValueError('original plan opening intent is malformed')
    if any(positions.get(item['security_id'],Decimal(0)) != 0
           for item in selected.get('opening_intents',{}).get('intents',[])):
        raise ValueError('original plan has contradictory opening intents')
    display = authority.get('sizing_display')
    if display is None:
        display = sizing_display_inputs(authority)
    return _project(plan=selected,positions=positions,observation_at=observed,tickers=tickers,**display)


def opening_sizing_basis(authority):
    """Extract small display inputs from a canonically loaded authority."""
    from sentinel.core.decision import _shadow_equity, publication_fingerprint
    from sentinel.core.session import SessionState
    from sentinel.execution.held_targets import retry_openings
    from sentinel.execution.target_reprojection import TargetProjectionRefused

    if authority.get('market_buy_policy_sha256') or not authority.get('marks'):
        return None
    try:
        shadow = authority['shadow_state']
        held_basis = authority.get('held_share_targets', {})
        if (not any(order.get('intended_dollars') is not None for order in shadow.get('pending', []))
                and not retry_openings(held_basis)):
            return None
        state = SessionState.from_dict(shadow, _copy_feed=False)
        return dict(shadow_snapshot_hash=state.state_hash, shadow_equity=str(_shadow_equity(state)),
            publication_fingerprint=publication_fingerprint(authority['publication']),
            marks=dict(authority['marks']),
            retained_targets=sorted(held_basis.get('targets', {})))
    except (ValueError, ArithmeticError, KeyError, TypeError, TargetProjectionRefused):
        return None


def _opening_estimates(conn, preview, plan_fingerprint, authority):
    from sentinel.execution import journal, protected_limits, target_reprojection

    try:
        policy = protected_limits.ProtectedLimitPolicy.from_env()
        if policy is None:
            return {}
        basis = (authority['opening_sizing_basis'] if 'opening_sizing_basis' in authority
                 else opening_sizing_basis(authority))
        if basis is None:
            return {}
        stored = journal.load_plan(conn, preview.plan_id)
        if (stored is None or stored.broker != 'alpaca' or stored.fingerprint() != plan_fingerprint
                or authority['plan_fingerprint'] != plan_fingerprint
                or basis['publication_fingerprint'] != stored.publication_fingerprint
                or basis['shadow_snapshot_hash'] != stored.shadow_snapshot_hash):
            return {}
        estimates = protected_limits.estimate_prior_close_openings(plan=stored,
            marks={sid: Decimal(price) for sid,price in basis['marks'].items()},
            shadow_equity=Decimal(basis['shadow_equity']), policy=policy,
            retained_targets=basis['retained_targets'])
        return {sid: protected_estimate(*estimate) for sid,estimate in estimates.items()}
    except (ValueError, ArithmeticError, KeyError, target_reprojection.TargetProjectionRefused):
        return {}  # An unavailable estimate remains visible and is never counted as an order.


def _with_opening_estimates(preview, estimates):
    legs = []
    for leg in preview.legs:
        if leg.opening_dollars is None or leg.action != 'BUY':
            legs.append(leg)
            continue
        estimate = estimates.get(leg.security_id)
        action = 'UNAVAILABLE' if estimate is None else 'BUY' if estimate.shares else 'SKIP'
        legs.append(PlannedLeg(**{**leg.model_dump(), 'action': action, 'opening_estimate': estimate}))
    return preview.model_copy(update={'legs': legs})


def still_current(conn, *, cycle_id, plan_id, broker=None, execute_at=None):
    """Reject obsolete queued notifications without broker calls or writes."""
    with conn.cursor() as cur:
        cur.execute("""SELECT EXISTS (SELECT 1 FROM sentinel_automation_cycles c
            JOIN sentinel_automation_control a ON a.id=1 AND a.enabled AND NOT a.kill_switch_engaged
              AND a.generation=c.control_generation AND a.deployment_id=c.deployment_id
              AND a.broker=c.broker AND a.broker_account_id=c.broker_account_id
              AND a.takeover_epoch=c.takeover_epoch
            JOIN sentinel_execution_plans p ON p.plan_id=c.plan_id
              AND p.deployment_id=c.deployment_id AND p.broker=c.broker
              AND p.broker_account_id=c.broker_account_id AND p.takeover_epoch=c.takeover_epoch
              AND p.decision_session=c.decision_session AND p.effective_session=c.effective_session
            WHERE c.cycle_id=%s AND p.plan_id=%s AND c.state IN ('PLAN_READY','WAITING_OPEN')
              AND NOT c.historical_state_only AND p.superseded_by IS NULL
              AND (%s::text IS NULL OR c.broker=%s)
              AND (%s::timestamptz IS NULL OR c.execute_at=%s)
              AND c.execute_at>clock_timestamp())""", (cycle_id,plan_id,broker,broker,execute_at,execute_at))
        return cur.fetchone()[0] is True


def _latest_plan_positions(cur, plan):
    cur.execute("SELECT o.positions,o.observed_at FROM sentinel_observations o "
        "JOIN sentinel_observation_provenance p ON p.observation_seq=o.seq "
        "WHERE p.broker=%s AND p.broker_account_id=%s AND o.completeness='COMPLETE' "
        "ORDER BY o.observed_at DESC,o.seq DESC LIMIT 1",(plan['broker'],plan['account']))
    return cur.fetchone()


def dated_ticker_rows(cur, session, identities):
    if len(identities)>100:
        raise ValueError('paper plan exceeds display holdings bound')
    cur.execute("SELECT security_id,ticker FROM sentinel_bars WHERE session=%s AND security_id=ANY(%s) "
        "UNION SELECT security_id,ticker FROM sentinel_defensive_bars WHERE session=%s AND security_id=ANY(%s)",
        (session,identities,session,identities))
    return cur.fetchall()


def read(conn, *, unnotified=False, authority_loader=None, expected_broker=None, display_model=None):
    """Bounded SELECT projection of one future current-generation plan."""
    with conn.cursor() as cur:
        binding_columns = (',c.deployment_id,c.takeover_epoch,c.control_generation,c.certificate_sha256,'
                           'c.config_sha256,c.rollout_mode,c.rollout_version' if display_model is not None else '')
        binding_guard = """JOIN sentinel_account_binding b ON b.id=1 AND b.ownership_state='SENTINEL_OWNED'
              AND (b.deployment_id,b.broker,b.broker_account_id,b.takeover_epoch)=
                  (c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch)
              AND (a.certificate_sha256,a.config_sha256,a.rollout_mode,a.rollout_version)=
                  (c.certificate_sha256,c.config_sha256,c.rollout_mode,c.rollout_version)
              AND (p.rollout_mode,p.rollout_version)=(c.rollout_mode,c.rollout_version)""" if display_model is not None else ''
        cur.execute(f"""SELECT c.cycle_id,p.plan_id,p.decision_session,p.effective_session,
            c.execute_at,p.created_at,p.target_basket,p.broker,p.broker_account_id,
            clock_timestamp(),c.plan_fingerprint,c.execution_open_at,p.account_nav,p.target_exposure{binding_columns}
            FROM sentinel_automation_cycles c
            JOIN sentinel_automation_control a ON a.id=1 AND a.enabled AND NOT a.kill_switch_engaged
              AND a.generation=c.control_generation AND a.deployment_id=c.deployment_id
              AND a.broker=c.broker AND a.broker_account_id=c.broker_account_id
              AND a.takeover_epoch=c.takeover_epoch
            JOIN sentinel_execution_plans p ON p.plan_id=c.plan_id
              AND p.deployment_id=c.deployment_id AND p.broker=c.broker
              AND p.broker_account_id=c.broker_account_id AND p.takeover_epoch=c.takeover_epoch
              AND p.decision_session=c.decision_session AND p.effective_session=c.effective_session
            {binding_guard}
            WHERE c.state IN ('PLAN_READY','WAITING_OPEN') AND NOT c.historical_state_only
              AND p.superseded_by IS NULL AND c.execute_at>clock_timestamp()
              AND (%s::text IS NULL OR c.broker=%s)
              AND (NOT %s OR NOT EXISTS (SELECT 1 FROM sentinel_alert_outbox o
                WHERE o.idempotency_key='next-open-plan:'||c.cycle_id||':'||p.plan_id))
            ORDER BY c.execute_at LIMIT 2""", (expected_broker,expected_broker,unnotified))
        values = cur.fetchall()
        if len(values)>1:
            raise ValueError('multiple current next-open plans')
        if not values:
            return None
        fields = ('cycle_id','plan_id','decision_session','effective_session','execute_at',
                  'created_at','target_basket','broker','account','now','plan_fingerprint','execution_open_at',
                  'account_nav','target_exposure')
        row = values[0]
        plan = dict(zip(fields, row[:len(fields)], strict=True))
        observation = _latest_plan_positions(cur, plan) if display_model is None else None
        cur.execute('SELECT session,state FROM sentinel_processed_sessions WHERE cursor_name=%s',
                    ('plan-opening-intents:v1:'+plan['plan_id'],))
        opening = cur.fetchone()
        if opening:
            if opening[0] != plan['effective_session']:
                raise ValueError('paper opening intent session differs')
            plan['opening_intents'] = opening[1]
        from sentinel import dual_plan_authority
        loader = authority_loader or dual_plan_authority.load_authority
        if display_model is not None:
            saved = display_model.lookup(conn, plan, row[len(fields):])
            if saved is not None or display_model.published_only:
                return saved
        sizing = loader(conn, plan_id=plan['plan_id'])
        dated = sizing is not None and 'broker_observation' in sizing
        if display_model is not None and dated:
            position_ids = {item['instrument']['security_id'] for item in sizing['broker_observation']['positions']}
        else:
            if display_model is not None:
                observation = _latest_plan_positions(cur, plan)
            position_ids = set(observation[0] if observation else {})
        identities = sorted(set(plan['target_basket']) | position_ids)
        labels = dated_ticker_rows(cur, plan['decision_session'], identities)
        tickers = dict(sizing['tickers']) if sizing else {}
        for sid,ticker in labels:
            if sid in tickers and tickers[sid] != ticker:
                raise ValueError('planned security ticker is ambiguous')
            tickers[sid] = ticker
        if dated:
            preview = project_original_intent(dict(plan,broker_account_id=plan['account']),dict(sizing,tickers=tickers))
            if display_model is not None and (preview.buy_policy is not None or not any(
                    leg.opening_dollars is not None and leg.action == 'BUY' for leg in preview.legs)):
                display_model.remember(preview, identities, labels)
        else:
            preview = project(plan=plan,positions=observation[0] if observation else None,
                observation_at=observation[1] if observation else None,tickers=tickers,now=plan['now'])
        if preview.buy_policy is not None:
            return preview
        if not any(leg.opening_dollars is not None and leg.action == 'BUY' for leg in preview.legs):
            return preview
        estimates = (_opening_estimates(conn, preview, plan['plan_fingerprint'], sizing)
                     if sizing and 'broker_observation' in sizing else {})
        return _with_opening_estimates(preview, estimates)
