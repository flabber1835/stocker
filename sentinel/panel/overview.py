"""The plan-first dashboard projection. Pure formatting of admitted facts only.

The full operational rows remain the source of status and freshness. Moving a
fact into this overview must never extend its authority or turn a target into
a broker holding. This module performs no reads, writes, clock calls or trades.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from html import escape
from zoneinfo import ZoneInfo

from sentinel.panel.model import FAIL, MARKET_BUY_OBSERVATION, OK, PENDING, UNKNOWN, Panel, PaperOrderOutcome, ShadowSlot
from sentinel.panel.presentation import describe, opening_wait_label, preparation_stage, visible_preparation
from sentinel.panel.run_progress import confirmed_sent, order_summary


def _esc(value) -> str:
    return escape(str(value), quote=True)


def _account_mode(panel: Panel) -> str:
    if panel.is_live_trading:
        return 'LIVE'
    row = panel.row('trading_environment')
    if row is None or (row.status == OK and row.value == 'PAPER · simulation'):
        return 'PAPER'
    return 'UNCONFIRMED'


def _budget_label(panel: Panel) -> str:
    return {'LIVE': 'live account budget', 'PAPER': 'paper budget'}.get(_account_mode(panel), 'account budget')


def _quantity(value: Decimal | None) -> str:
    if value is None:
        return 'Unavailable'
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _clock(value: datetime | None) -> str:
    if value is None:
        return 'Unavailable'
    local = value.astimezone(ZoneInfo('America/Los_Angeles'))
    return local.strftime('%b %d, %Y · %I:%M %p Pacific').replace(' 0', ' ')


def _stamp(value: datetime | None, *, label: str, reopen: bool = False) -> str:
    marker = ' data-reopen-date' if reopen else ''
    return '<p class="overview-evidence"'+marker+'>'+_esc(label)+' '+_esc(_clock(value))+'</p>'


def _outcome_text(outcome: PaperOrderOutcome) -> str:
    filled = _quantity(outcome.filled_quantity)
    total = _quantity(outcome.quantity) if outcome.quantity is not None else None
    if outcome.state == 'FILLED':
        state = 'filled'
    elif outcome.state == 'CANCELLED':
        # The command journal normalizes native cancellation and expiry. It
        # does not retain enough native evidence to distinguish their causes.
        state = 'ended unfilled' if outcome.filled_quantity == 0 else 'ended partially filled'
    elif outcome.state == 'REJECTED':
        state = 'rejected'
    elif outcome.state == 'PARTIALLY_FILLED':
        state = 'partially filled; remainder not confirmed complete'
    elif outcome.state == 'ACKNOWLEDGED':
        state = 'recorded as working'
    elif outcome.state == 'CANCEL_PENDING':
        state = 'cancellation pending'
    elif outcome.state == 'UNKNOWN':
        state = 'outcome uncertain'
    elif outcome.state in {'PLANNED', 'SEND_PENDING'}:
        state = 'submission not confirmed'
    else:
        state = 'superseded; final broker outcome not established'
    if outcome.notional is not None:
        return f'Previous buy {state} · ${outcome.notional:,.2f} requested · {filled} shares filled'
    return f'Previous {outcome.side.lower()} {state} · {filled}/{total} shares filled'


def _outcome_html(outcome: PaperOrderOutcome) -> str:
    return (
        '<div class="plan-outcome" data-order-state="'+_esc(outcome.state)+'">'
        +_esc(_outcome_text(outcome))
        +'<details class="overview-inline-details" data-detail-key="overview-order-'
        +_esc(outcome.broker_order_id)+'"><summary>Order evidence</summary>'
        '<div class="detail-body">Recorded '+_esc(_clock(outcome.observed_at))
        +'<br>Client order: '+_esc(outcome.client_key)
        +'<br>Broker order: '+_esc(outcome.broker_order_id)+'</div></details></div>')


def _leg_html(leg, outcomes, *, budget_label='paper budget') -> str:
    estimate = leg.opening_estimate
    if estimate is not None:
        action = 'Buy' if estimate.shares else 'Skip'
        quantity = (_quantity(estimate.shares)+(' estimated share' if estimate.shares==1 else ' estimated shares') if estimate.shares
                    else 'Budget below one share')
    elif leg.action == 'UNAVAILABLE':
        if leg.opening_dollars is not None and leg.reason is None:
            action, quantity = 'Estimate unavailable', 'Quantity pending'
        else:
            action, quantity = 'Change unavailable', (
                'Corporate action pending' if leg.reason == 'CORPORATE_ACTION_PENDING' else
                'Sizing evidence unavailable' if leg.reason == 'REFERENCE_UNAVAILABLE'
                else 'Recorded shares unavailable')
    elif leg.action == 'SKIP':
        action, quantity = 'Skip', 'Budget below minimum order'
    elif leg.purchase_notional is not None:
        action, quantity = 'Buy', f'${leg.purchase_notional:,.2f} market order'
    elif leg.opening_dollars is not None:
        action, quantity = 'Buy', f'${leg.opening_dollars:,.2f} budget'
    elif leg.action in {'BUY', 'SELL'}:
        action = leg.action.title()
        amount = abs(leg.change_quantity) if leg.change_quantity is not None else None
        quantity = _quantity(amount)+' '+('share' if amount == 1 else 'shares')
    else:
        action, quantity = 'Keep', _quantity(leg.target_quantity)+' shares'
    target = (f'${estimate.account_budget:,.2f} {budget_label} · ${estimate.limit_price:,.2f} limit'
              if estimate is not None else
              'Target pending' if leg.reason == 'CORPORATE_ACTION_PENDING' else
              f'${leg.opening_dollars:,.2f} strategy intent · sizing unavailable'
              if leg.opening_dollars is not None and leg.action == 'UNAVAILABLE' else
              f'${leg.opening_dollars:,.2f} budget · shares determined at execution'
              if leg.opening_dollars is not None else _quantity(leg.target_quantity)+' target')
    prior = ''.join(_outcome_html(outcome) for outcome in outcomes
                    if outcome.security_id == leg.security_id and outcome.side == leg.action)
    return (
        '<li class="plan-leg '+_esc(leg.action.lower())+'" data-security-id="'+_esc(leg.security_id)+'">'
        '<div class="plan-leg-main"><strong class="plan-ticker">'+_esc(leg.ticker)+'</strong>'
        '<span class="plan-action">'+_esc(action)+'</span>'
        '<strong class="plan-quantity">'+_esc(quantity)+'</strong></div>'
        '<div class="plan-leg-basis">'+_esc(_quantity(leg.current_quantity))+' recorded → '
        +_esc(target)+'</div>'+prior+'</li>')


def _plan_html(panel: Panel, *, current: bool = True) -> str:
    row = panel.row('paper_plan')
    plan = row.paper_plan if row is not None else None
    budget_label = _budget_label(panel)
    # The saved plan expires at the same boundary as its original row. Neither
    # the overview nor a retained response can promote an expired plan.
    admitted = row is not None and row.can_show_paper_plan(panel.now)
    if not admitted:
        if row is not None and row.awaiting_plan_adoption(panel.now):
            return ('<section class="overview-card next-plan" aria-labelledby="next-plan-title">'
                    '<h2 id="next-plan-title">Next trading plan</h2>'
                    '<p>Plan saved · awaiting verification for scheduled execution.</p></section>')
        unavailable = any(item is not None and item.effective_status(panel.now) in {FAIL, UNKNOWN}
                          for item in (row, panel.row('trading_run'),
                                       panel.row('completed_trading_run')))
        if not unavailable and visible_preparation(panel) is not None:
            return ''  # The dated preparation card already describes this absence.
        message = 'Saved trading plan unavailable.' if unavailable else 'Next trading plan pending.'
        return ('<section class="overview-card next-plan" aria-labelledby="next-plan-title">'
                '<div class="overview-heading"><h2 id="next-plan-title">Next trading plan</h2></div>'
                '<p class="overview-unavailable">'+_esc(message)+'</p>'
                '<p class="overview-note">Open System details for the recorded preparation and execution status.</p>'
                '</section>')
    actions = [leg for leg in plan.legs if leg.action != 'HOLD']
    opened = plan.execution_open_at
    minutes = max(0, int((opened-panel.now).total_seconds()+59)//60) if opened is not None else 0
    days, remainder = divmod(minutes, 1440)
    hours, minutes = divmod(remainder, 60)
    parts = [f'{value} {unit}'+('s' if value != 1 else '')
             for value, unit in ((days, 'day'), (hours, 'hour'), (minutes, 'minute'))
             if value or unit == 'minute']
    countdown = ('Market-open time not current' if not current else
                 'Market-open time unavailable' if opened is None else
                 'Market open in '+ ' '.join(parts) if opened > panel.now else 'Scheduled market open reached')
    outcomes = row.visible_order_outcomes(panel.now)
    changes = (''.join(_leg_html(leg, outcomes, budget_label=budget_label) for leg in actions)
               if actions else '<li class="no-plan-changes">No share changes in the saved plan.</li>')
    targets = ''.join(
        '<tr><th scope="row">'+_esc(leg.ticker)+'</th><td>'+_esc(leg.action.title())+'</td><td>'
        +_esc(_quantity(leg.current_quantity))+'</td><td>'
        +_esc(f'${leg.opening_estimate.account_budget:,.2f} {budget_label}'
               if leg.opening_estimate is not None else
               f'${leg.opening_dollars:,.2f} strategy intent' if leg.opening_dollars is not None
               else _quantity(leg.target_quantity))+'</td></tr>' for leg in plan.legs)
    note = ('Dollar purchases assume fractional eligibility; otherwise whole-share market orders apply. '
            'Amounts reserve $1 per purchase. Eligibility and funding are checked at execution.'
            if plan.buy_policy == 'FRACTIONAL_MARKET_DAY_V1' else
            'Market orders and funding are checked at execution.' if plan.buy_policy == 'MARKET_DAY_V1'
            else 'Buy limits and funding are checked at execution.')
    return (
        '<section class="overview-card next-plan" aria-labelledby="next-plan-title" data-reopen-kind="plan"'
        f' data-reopen-title="Saved {_account_mode(panel).lower()} plan">'
        '<div class="overview-heading"><div>'
        '<h2 id="next-plan-title">Next trading plan</h2></div>'
        f'<span class="overview-tag">{_account_mode(panel)}</span></div>'
        '<div class="plan-schedule"><strong id="market-open-countdown" data-market-open-at="'
        +_esc(opened.isoformat() if opened is not None else '')+'">'+_esc(countdown)+'</strong></div>'
        +('' if current else '<p class="overview-retained">Last known saved plan · status refreshing.</p>')
        +'<ul class="plan-legs">'+changes+'</ul>'
        '<p class="overview-note">Saved proposals, not submitted orders or fills. '+_esc(note)+'</p>'
        +'<p class="overview-evidence" data-reopen-date>Trading session '+_esc(plan.effective_session)
        +' · Saved '+_esc(_clock(plan.created_at))+'</p>'
        +_stamp(plan.observation_at, label='Recorded shares:', reopen=True)
        +'<details class="overview-disclosure" data-detail-key="overview-all-targets"><summary>All saved targets <span>'
        +str(len(plan.legs))+'</span></summary><div class="detail-body">'
        '<div class="overview-table-scroll"><table><thead><tr><th>Ticker</th><th>Action</th>'
        '<th>Recorded shares</th><th>Target</th></tr></thead><tbody>'+targets+'</tbody></table></div>'
        '<p class="overview-note">Decision close: '+_esc(plan.decision_session)+'. Saved '
        +_esc(_clock(plan.created_at))+'. Targets are estimates based on the dated account snapshot.</p>'
        '</div></details></section>')


def _preparation_html(panel: Panel, *, refresh_pending: bool = False) -> str:
    planned = panel.row('paper_plan')
    if planned is not None and (planned.awaiting_plan_adoption(panel.now) or planned.can_show_paper_plan(panel.now)):
        return ''
    work = visible_preparation(panel)
    if work is None:
        return ''
    stage = preparation_stage(panel)
    if stage is None:
        return ''
    if refresh_pending:
        stage = 'Last known · '+stage
    date = work.effective_session.strftime('%A, %b %d').replace(' 0', ' ')
    retry = (_stamp(work.next_retry, label='Recorded retry:')
             if work.state in {'WAIT_SOURCE', 'RETRY_WAIT'} and work.next_retry is not None else '')
    return (
        '<section class="overview-card next-plan" aria-labelledby="preparation-title" data-reopen-kind="plan"'
        f' data-reopen-title="Recorded plan preparation · {_account_mode(panel)}">'
        '<div class="overview-heading"><div>'
        '<h2 id="preparation-title">Next trading plan · preparing</h2></div>'
        f'<span class="overview-tag">{_account_mode(panel)}</span></div>'
        '<div class="plan-schedule"><strong>'+_esc(date)+'</strong>'
        '<span>Plan not ready yet</span></div>'
        '<p id="preparation-stage" class="overview-note">'+_esc(stage)+'</p>'
        '<p class="overview-note">'+_esc(work.recorded_counts())+'.</p>'
        '<p class="overview-note">Closing session: '+_esc(work.decision_session)
        +'. These recorded counters do not estimate completion time.</p>'
        +_stamp(work.last_progress_at, label='Last recorded progress:', reopen=True)+retry+'</section>')


def _run_html(panel: Panel, *, last_known=False) -> str:
    row = panel.row('trading_run')
    historical = row is None
    if historical:
        row = panel.row('completed_trading_run')
    if row is None or not row.can_show_trading_run(panel.now):
        return ''
    run = row.trading_run
    no_orders = run.state == 'SUCCEEDED' and not run.orders
    heading = ('Today’s run · no orders placed' if no_orders else
               'Today’s trades · completed' if run.state == 'SUCCEEDED'
               else 'Today’s run · partially completed' if run.unsent_at_cutoff
                    and any(order.filled_quantity > 0 for order in run.orders)
               else 'Today’s run · opening window closed' if run.unsent_at_cutoff
               else 'Today’s run · superseded' if run.state == 'SUPERSEDED'
               else 'Today’s trading plan')
    stage = {'EXECUTING':'Trading in progress','RECONCILING':'Reconciling fills',
             'RETRY_WAIT':'Waiting for the next check','SUCCEEDED':'Run completed',
             'FAILED':'Run failed','ABANDONED':'Run abandoned','SUPERSEDED':'Run superseded',
             'PLAN_READY':'Plan ready','WAITING_OPEN':opening_wait_label(
                 panel.now if not historical else None, run.intent.execution_open_at, run.intent.execute_at)}[run.state]
    if run.unsent_at_cutoff:
        stage = 'Opening window closed'
    if last_known:
        heading = 'Last recorded trading run'
        stage = f'{stage} at the last update'
    rows = []
    for leg in run.intent.legs:
        allocation = next((item for item in run.purchase_allocations if item.security_id == leg.security_id), None)
        unsent = run.unsent_at_cutoff.get(leg.security_id)
        action = unsent.side if unsent is not None else 'BUY' if allocation is not None else leg.action
        if action == 'HOLD':
            continue
        orders = [item for item in run.orders if item.security_id == leg.security_id]
        sent = [item for item in orders if confirmed_sent(item)]
        filled = sum((item.filled_quantity for item in orders),Decimal(0))
        submitted = sum((item.quantity for item in sent if item.quantity is not None),Decimal(0))
        submitted_dollars = sum((item.notional for item in sent if item.notional is not None),Decimal(0))
        value = sum((item.filled_quantity*(item.filled_average_price or Decimal(0))
                     for item in orders),Decimal(0))
        states = {item.state for item in orders}
        skipped = run.below_whole_share.get(leg.security_id)
        state = ('Skipped · budget below one share' if skipped is not None else
                 'Outcome uncertain' if 'UNKNOWN' in states else 'Cancellation pending'
                 if 'CANCEL_PENDING' in states else 'Submission not confirmed'
                 if 'SEND_PENDING' in states else 'Filled' if orders and states=={'FILLED'}
                 else 'Partly filled' if filled>0 else 'Rejected' if 'REJECTED' in states
                 else 'Ended unfilled' if states and states<={'CANCELLED','REJECTED','SUPERSEDED'}
                 else 'Working' if states & {'ACKNOWLEDGED','PARTIALLY_FILLED'}
                 else 'Unsent · opening window closed' if unsent is not None
                 else 'Planned · no confirmed submission' if states == {'PLANNED'}
                 else 'Awaiting submission' if run.state in {
                     'PLAN_READY','WAITING_OPEN','EXECUTING','RECONCILING','RETRY_WAIT'}
                 else 'No order recorded')
        amount = (f'${skipped.account_budget:,.2f} {_budget_label(panel)}' if skipped is not None else
                  f'${leg.opening_dollars:,.2f} strategy intent' if leg.opening_dollars is not None
                  else _quantity(abs(leg.change_quantity) if leg.change_quantity is not None else None)+' shares')
        progress = (state+' · '+_quantity(filled)+'/'+_quantity(submitted)+' submitted shares filled'
                    if submitted else state)
        if submitted_dollars:
            progress = state+f' · ${submitted_dollars:,.2f} requested · '+_quantity(filled)+' shares filled'
        if allocation is not None:
            amount = f'Budget ${allocation.budget:,.2f}'
            progress += (' · Remaining budget pending evidence' if allocation.remaining_budget is None
                         else f' · ${allocation.remaining_budget:,.2f} remaining allocation')
            if allocation.status not in {'COMPLETE', 'PENDING'}:
                progress += ' · '+allocation.status.replace('_', ' ').lower()
        if filled:
            progress += ' · avg $'+f'{value/filled:,.2f}'
        if unsent is not None:
            remaining = (f'${unsent.notional:,.2f}' if unsent.notional is not None
                         else _quantity(unsent.quantity)+' shares')
            if orders:
                progress += ' · '+remaining+' unsent at cutoff'
            else:
                amount = remaining+' unsent'
        detail = ''.join('<p>'+_esc(item.state)+' · '+_quantity(item.filled_quantity)
            +(f' shares / ${item.notional:,.2f} requested' if item.notional is not None
              else '/'+_quantity(item.quantity)+' shares')+' · '+_esc(_clock(item.observed_at))
            +'<br>'+_esc(item.order_terms['order_type'].title())
            +(' $'+_esc(item.order_terms['limit_price']) if item.order_terms['limit_price'] is not None else '')
            +' · '+_esc(item.order_terms['time_in_force'].upper())
            +'<br>Client order: '+_esc(item.client_key)+'<br>Broker order: '
            +_esc(item.broker_order_id or 'Not confirmed')+'</p>' for item in orders)
        if skipped is not None:
            detail = (f'<p>${skipped.limit_price:,.2f} limit · '
                      f'Original strategy intent ${leg.opening_dollars:,.2f}</p>')
        rows.append('<li class="plan-leg '+('skip' if skipped is not None else action.lower())+'"><div class="plan-leg-main">'
            '<strong class="plan-ticker">'+_esc(leg.ticker)+'</strong><span class="plan-action">'
            +_esc('Skip' if skipped is not None else action.title())+'</span><strong class="plan-quantity">'+_esc(amount)
            +'</strong></div><p class="run-progress">'+_esc(progress)+'</p>'
            +('<details class="overview-inline-details" data-detail-key="run-'+_esc(leg.security_id)
              +'"><summary>'+('Order details' if orders else 'Execution details')
              +'</summary><div class="detail-body">'+detail+'</div></details>' if detail else '')+'</li>')
    recorded_note = ''
    if historical:
        future = panel.row('paper_plan')
        next_note = ('' if future is not None and future.can_show_paper_plan(panel.now)
                     else ' The next trading plan is unavailable.' if future is not None
                         and future.effective_status(panel.now) in {FAIL, UNKNOWN}
                     else ' The next trading plan is pending.')
        recorded_note = '<p class="overview-note">'+(
            'Recorded opening result.' if run.unsent_at_cutoff else 'Recorded completed run.')+next_note+'</p>'
    summary = order_summary(run)
    if summary:
        summary = '<p class="run-order-counts">'+_esc(summary)+'</p>'
    if any(order.state in {'UNKNOWN', 'SEND_PENDING', 'CANCEL_PENDING'} for order in run.orders):
        summary += '<p class="overview-note">Broker reconciliation must confirm the outstanding orders before a retry.</p>'
    elif run.unsent_at_cutoff:
        summary += '<p class="overview-note">The opening window has closed for the remaining trades.</p>'
    return ('<section class="overview-card current-trades" aria-labelledby="current-trades-title" data-reopen-kind="run"'
        f' data-reopen-title="Recorded trading run · {_account_mode(panel)}">'
        '<div class="overview-heading"><h2 id="current-trades-title">'+_esc(heading)+'</h2>'
        f'<span class="overview-tag">{_account_mode(panel)}</span></div><div class="plan-schedule"><strong>'
        +_esc(run.intent.effective_session.strftime('%A, %b %d'))+'</strong><span>'+_esc(stage)
        +'</span></div>'+summary+'<ul class="plan-legs">'+(''.join(rows) or '<li>No share changes in this plan.</li>')
        +'</ul><p class="overview-note">Original saved plan; progress comes from recorded orders. '
        'Post-close account verification is separate.</p>'
        +recorded_note
        +_stamp(row.as_of,label='Progress recorded:', reopen=True)+'</section>')


def _account_html(panel: Panel) -> str:
    row = panel.row('alpaca_account')
    account = row.paper_account if row is not None and row.can_show_paper_account(panel.now) else None
    mode = _account_mode(panel)
    label = 'Recorded account · mode unconfirmed' if mode == 'UNCONFIRMED' else f'Recorded {mode.lower()} account'
    if account is None:
        return ('<section class="overview-card account-overview" aria-labelledby="account-overview-title">'
                f'<h2 id="account-overview-title">{label}</h2>'
                '<p class="overview-unavailable">Account totals unavailable.</p></section>')
    posting = account.cash_posting
    inference = account.inferred_fee
    inferred_note = '' if inference is None else (
        '<p class="overview-note">A $'+f'{inference.debit:,.2f}'
        +' fee for '+_esc(inference.business_day.isoformat())
        +' was inferred from reconciled account cash because Alpaca omitted its amount.'
        +(' Alpaca later confirmed the amount.' if inference.confirmed else '')+'</p>')
    posting_note = '' if posting is None else (
        '<p class="overview-note">At the last cash reconciliation, unconfirmed credits were '
        f'${posting.credit:,.2f} and reserved debits were ${posting.reserved_debit:,.2f}. '
        f'The cash ceiling before order reservations was ${posting.funding_ceiling:,.2f}.</p>'
        + _stamp(posting.observed_at, label='Cash last checked:'))
    market_buying_power = (
        '<div><span>Broker buying power</span><strong>$'+f'{account.buying_power:,.2f}'
        +'</strong></div>' if posting is not None or row.recovery is not None
        and row.recovery.phase == MARKET_BUY_OBSERVATION else '')
    return (
        '<section class="overview-card account-overview" aria-labelledby="account-overview-title" data-reopen-kind="account">'
        f'<div class="overview-heading"><h2 id="account-overview-title">{label}</h2>'
        '<span class="overview-tag">ALPACA</span></div>'
        '<div class="account-stats"><div><span>Account value</span><strong>$'+f'{account.equity:,.2f}'
        +'</strong></div><div><span>Cash · '+f'{account.cash/account.equity*100:.1f}'
        +'%</span><strong>$'+f'{account.cash:,.2f}'+'</strong></div>'
        +market_buying_power+'</div>'+posting_note+inferred_note
        +_stamp(account.observed_at, label='Account snapshot:', reopen=True)+'</section>')


def _slot_html(slot: ShadowSlot) -> str:
    number = f'{slot.slot_id+1:02d}'
    if slot.state == 'OCCUPIED':
        main = _esc(slot.ticker)
        state = 'Exit signalled' if slot.exit_pending else 'Holding'
        detail = 'Model quantity: '+_quantity(slot.model_quantity)+' shares.'
        if slot.exit_pending:
            detail += ' Pending strategy exit'+(': '+str(slot.exit_reason) if slot.exit_reason else '')+'.'
    elif slot.state == 'COOLING':
        main = str(slot.cooldown_remaining)
        state = 'session left' if slot.cooldown_remaining == 1 else 'sessions left'
        detail = (f'Cooldown: {slot.cooldown_elapsed} of {slot.cooldown_total} trading sessions completed. '
                  'This slot retains cash while cooling down.')
    elif slot.state == 'RESERVED':
        main, state = _esc(slot.ticker), 'Entry pending'
        detail = 'The strategy reserved this slot for a pending entry.'
    else:
        main, state = 'Ready', 'Awaiting signal'
        detail = 'Cooldown complete. Available for a qualifying strategy entry; no purchase is promised.'
    css = slot.state.lower()+(' exit-pending' if slot.exit_pending else '')
    return (
        '<li class="slot-tile '+css+'" data-slot-id="'+str(slot.slot_id)+'" data-slot-state="'+slot.state+'">'
        '<span class="slot-number">Slot '+number+'</span><strong class="slot-main">'+main+'</strong>'
        '<span class="slot-state">'+_esc(state)+'</span>'
        '<details class="slot-evidence" data-detail-key="overview-slot-'+str(slot.slot_id)+'">'
        '<summary><span class="sr-only">Slot '+number+' </span>Details</summary>'
        '<div>'+_esc(detail)+'<br>Canonical slot index: '+str(slot.slot_id)+'.</div></details></li>')


def _slots_html(panel: Panel) -> str:
    row = panel.row('book')
    book = row.shadow_book if row is not None and row.can_show_shadow_book(panel.now) else None
    if book is None or not book.slots:
        return ('<section class="overview-card core-slots" aria-labelledby="core-slots-title">'
                '<h2 id="core-slots-title">Wealth Core slots</h2>'
                '<p class="overview-unavailable">Canonical slots unavailable.</p>'
                '<p class="overview-note">Missing evidence is not treated as empty or ready slots.</p></section>')
    counts = {state: sum(slot.state == state for slot in book.slots)
              for state in ('OCCUPIED', 'COOLING', 'RESERVED', 'READY')}
    badges = ''.join('<span>'+str(counts[state])+' '+label+'</span>' for state, label in (
        ('OCCUPIED', 'held'), ('COOLING', 'cooling'), ('RESERVED', 'reserved'), ('READY', 'ready'))
        if counts[state] or state in {'OCCUPIED', 'COOLING'})
    exposure_row = panel.row('exposure')
    exposure = ('<span class="overview-tag">Planned Core '+_esc(describe(exposure_row, OK)[1])+'</span>'
                if exposure_row is not None and exposure_row.effective_status(panel.now) == OK else '')
    historical = row.effective_status(panel.now) != OK
    return (
        '<section class="overview-card core-slots" aria-labelledby="core-slots-title" data-reopen-kind="book" data-reopen-session="'
        +_esc(book.session)+'">'
        '<div class="overview-heading"><div><p class="overview-eyebrow">The strategy book</p>'
        '<h2 id="core-slots-title">Wealth Core · '+str(len(book.slots))+' slots</h2></div>'+exposure+'</div>'
        '<p class="slot-counts">'+badges+'</p>'
        +('<p class="overview-history">Last attested through '+_esc(book.session)
          +' · current session not verified.</p>' if historical else '')
        +'<ol class="slot-grid" aria-label="Canonical strategy slots">'
        +''.join(_slot_html(slot) for slot in sorted(book.slots, key=lambda item: item.slot_id))+'</ol></section>')


def overview_html(panel: Panel, *, refresh_pending: bool = False) -> str:
    """Render admitted trading intent, account totals and canonical slot facts."""
    retained = ('<p class="overview-retained">Last known overview · refreshing status. '
                'The original evidence times are shown below.</p>' if refresh_pending else '')
    css = 'overview retained-overview' if refresh_pending else 'overview'
    from sentinel.panel import delivery
    safe = delivery.payload_panel(panel)
    def section(html, keys):
        current = not refresh_pending and all(delivery.row_current(panel, row)
            for key in keys if (row := panel.row(key)) is not None)
        marker = 'data-current="'+str(current).lower()+'" '
        if not current:
            html = html.replace('class="overview-card ', 'class="overview-card scope-not-current ', 1)
        return html.replace('<section ', '<section '+marker, 1)
    # A receipt invalidation withdraws currentness, not the identity/content of
    # an immutable saved intent. Keep that distinction in presentation only;
    # payload_panel and every health/financial consumer retain their strict gate.
    original_plan = panel.row('paper_plan')
    plan_view = safe
    plan_current = (not refresh_pending and original_plan is not None
                    and delivery.row_current(panel, original_plan))
    if (original_plan is not None and not plan_current
            and original_plan.can_show_paper_plan(panel.now)):
        plan_view = replace(safe, rows=[original_plan if row.key == 'paper_plan' else row
                                       for row in safe.rows])
    elif (panel.observation_retained and panel.observation_generated_at is not None
            and original_plan is not None and not plan_current
            and original_plan.can_show_paper_plan(panel.observation_generated_at)):
        plan_view = replace(safe, now=panel.observation_generated_at,
            rows=[original_plan if row.key == 'paper_plan' else row for row in safe.rows])
    saved = plan_view.row('paper_plan')
    run = panel.row('trading_run') or panel.row('completed_trading_run')
    last_known = bool(run is not None and not delivery.row_current(panel, run)
                      and panel.observation_generated_at is not None
                      and panel.observation_valid_until is not None and panel.now < panel.observation_valid_until
                      and run.can_show_trading_run(panel.now))
    same_intent = (saved is not None and saved.can_show_paper_plan(safe.now)
                   and run is not None and run.trading_run is not None
                   and run.trading_run.state in {'PLAN_READY', 'WAITING_OPEN'}
                   and not run.trading_run.orders
                   and run.effective_status(safe.now) not in {FAIL, UNKNOWN}
                   and run.trading_run.intent.plan_id == saved.paper_plan.plan_id)
    runs = (section(_run_html(panel if last_known else safe, last_known=last_known), (run.key,))
            if run is not None and not same_intent else '')
    has_plan = saved is not None and (saved.can_show_paper_plan(plan_view.now)
                                      or saved.awaiting_plan_adoption(plan_view.now))
    plan = section(_plan_html(plan_view, current=plan_current), ('paper_plan',)) if has_plan or not runs else ''
    account_view = panel
    account_row = panel.row('alpaca_account')
    if (panel.observation_retained and panel.observation_generated_at is not None
            and account_row is not None and not delivery.row_current(panel, account_row)
            and account_row.can_show_paper_account(panel.observation_generated_at)):
        account_view = replace(panel, now=panel.observation_generated_at)
    account = section(_account_html(account_view), ('alpaca_account',))
    if panel.row('alpaca_account') is not None and not delivery.row_current(panel, panel.row('alpaca_account')):
        account = account.replace('</h2>', '</h2><p class="overview-retained">Last known account · original snapshot time below.</p>', 1)
    slots_view = safe
    book_row = panel.row('book')
    retained_book = (panel.observation_retained and panel.observation_generated_at is not None
        and book_row is not None and not delivery.row_current(panel, book_row)
        and book_row.can_show_shadow_book(panel.observation_generated_at))
    if retained_book:
        slots_view = replace(safe, now=panel.observation_generated_at,
            rows=[book_row if row.key == 'book' else row for row in safe.rows])
    slots = _slots_html(slots_view)
    if retained_book:
        slots = slots.replace('</h2>', '</h2><p class="overview-retained">Last known book · '
            'original session '+_esc(book_row.shadow_book.session)+'</p>'
            +_stamp(book_row.as_of, label='Book observation:'), 1)
    # Only a successful current selection can retire a saved device preview.
    # A failed read and an expired prior row are both insufficient.
    absent = (plan_current and original_plan.paper_plan is None
              and original_plan.effective_status(panel.now) == PENDING)
    identity = account_row.paper_account if account_row is not None else None
    revision = panel.display_basis.get('paper_revision', ())
    scope = (sha256(repr((_account_mode(panel), identity.account_id,
                          revision[0] if revision else None)).encode()).hexdigest()
             if identity is not None else '')
    return ('<main class="'+css+'" aria-label="Trading overview" data-reopen-scope="'+scope
            +'" data-reopen-plan-absent="'+str(absent).lower()+'">'
            '<p class="overview-withdrawn">Last known overview · status is not current.</p>'
            +retained
            +section(_preparation_html(plan_view, refresh_pending=refresh_pending), ('ingest',))
            +plan+runs
            +account+section(slots, ('book', 'exposure'))+'</main>')
