"""Agents: people who bring businesses to SafeNet and sell its plans at their own prices.

Each agent has a link (/a/<code>) that shows SafeNet with that agent's prices. A business that signs up through it, or
that the agent registers, stays the agent's customer (Tenant.agent_id): its Billing page shows the agent's prices, and
what it pays above SafeNet's own price is the agent's profit, fixed on each payment when it is made
(SubscriptionPayment.agent_amount). The agent takes the profit out to their registered phone; the platform admin sends it.

An agent's login is an Admin with role 'agent' and no business. Outside the pages here they count as a visitor who is
not signed in (guard), so nothing of any business can be opened with it.
"""
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal
from functools import wraps

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from flask_login import AnonymousUserMixin, current_user, login_required, logout_user
from itsdangerous import BadSignature, SignatureExpired
from sqlalchemy import func

import snippe
from i18n import tr
from models import (db, Admin, Agent, AgentPrice, AgentWithdrawal, BillingPlan, SubscriptionPayment, Tenant, WalletDeposit)
from tenancy import current_tenant, superadmin_required

log = logging.getLogger('safenet.agents')
bp = Blueprint('agents', __name__)
A = None                     # the app module (set by init): its helpers, looked up when called so tests can replace them

WELCOME_DAYS = 7             # how long the link to choose the first password works
TRIAL_EXTRA_DAYS = 7         # an agent can give a customer's free trial this many more days, once
CUSTOMERS_PER_DAY = 20       # an agent can register this many in a day
TOO_HIGH = 10                # a price above this many times SafeNet's is taken as a typing mistake
DEPOSIT_LEAST = snippe.MIN_AMOUNT   # an agent may add as little as the provider takes (Yas still needs 1,000)


def init(flask_app, core):
    global A
    A = core
    flask_app.register_blueprint(bp)


# ---------------------------------------------------------------- who may open what
# the other pages that need to know an agent is signed in
AGENT_ALSO = {'login', 'logout', 'signup', 'set_language', 'static', 'profile.page', 'profile.confirm_email'}


def guard():
    """Before every request: an agent gets the agent pages; everywhere else they are a visitor who is not signed in."""
    if not (current_user.is_authenticated and current_user.is_agent):
        return None
    agent, endpoint = current_user.agent, request.endpoint or ''
    if agent is None or agent.status != 'active' or not current_user.is_active:
        logout_user()
        flash(tr('This account is suspended. Please contact support.'), 'danger')
        return redirect(url_for('login'))
    if endpoint == 'dashboard':
        return redirect(url_for('agents.home'))
    if endpoint.startswith('agents.') or endpoint in AGENT_ALSO:
        return None
    g._login_user = AnonymousUserMixin()
    return None


def agent_required(fn):
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if not current_user.is_agent:
            abort(404)
        return fn(*args, **kwargs)
    return wrapper


# ---------------------------------------------------------------- prices
class PlanPrice:
    """What one plan costs a customer of `agent` (None: SafeNet's own price), and the agent's profit in it. Never less
    than SafeNet's price, also when SafeNet raises it above what the agent asks."""
    def __init__(self, plan, row=None):
        self.plan, self.row = plan, row
        self.monthly = max(row.price, plan.price) if row else plan.price
        own_year = plan.amount_for(12)
        if row and row.price_yearly is not None:
            self._year = max(row.price_yearly, own_year)
        else:
            self._year = own_year + 12 * (self.monthly - plan.price)
        # shown only when buying a year is a price of its own
        self.yearly = self._year if plan.price_yearly is not None or (row and row.price_yearly is not None) else None

    def amount_for(self, months):
        return self._year if months == 12 else self.monthly * months

    def profit_for(self, months):
        return self.amount_for(months) - self.plan.amount_for(months)


def selling(agent):
    """The agent if their prices apply (a suspended agent's customers pay SafeNet's own prices)."""
    return agent if agent is not None and agent.status == 'active' else None


def prices_for(plans, agent):
    rows = {r.billing_plan_id: r for r in agent.prices} if selling(agent) else {}
    return {p.id: PlanPrice(p, rows.get(p.id)) for p in plans if p is not None}


def by_code(code):
    code = str(code or '').strip().lower()[:32]
    return selling(Agent.query.filter_by(code=code).first()) if code else None


def visitor_agent():
    """Whose prices someone on the public pages sees: their business's agent, else the agent whose link they opened."""
    if current_user.is_authenticated and not current_user.is_agent:
        tenant = current_tenant()
        return selling(tenant.agent) if tenant else None
    return by_code(session.get('agent_code'))


# ---------------------------------------------------------------- money
def _sum(query, col):
    return Decimal(str(query.with_entities(func.coalesce(func.sum(col), 0)).scalar()))


def profits(agent_id=None, pf=None):
    """Paid subscription payments with a profit for an agent (or for all of them), within a _day_period."""
    q = SubscriptionPayment.query.filter(SubscriptionPayment.status == 'paid', SubscriptionPayment.agent_amount > 0,
                                         *A._within(pf, func.coalesce(SubscriptionPayment.paid_at, SubscriptionPayment.created_at)))
    return q.filter(SubscriptionPayment.agent_id == agent_id) if agent_id else q


def deposited(agent_id):
    """What an agent added by mobile money (to reach a withdrawal: e.g. 6,000 of profit + 500 = 5,000 out + the 1,500 fee)."""
    return _sum(WalletDeposit.query.filter(WalletDeposit.agent_id == agent_id, WalletDeposit.status == 'paid'), WalletDeposit.amount)


def balance(agent_id):
    """(what can be taken out, earned so far, taken out or asked for). Deposits count as what can be taken out."""
    earned = _sum(profits(agent_id), SubscriptionPayment.agent_amount)
    out = _sum(AgentWithdrawal.query.filter(AgentWithdrawal.agent_id == agent_id,
                                            AgentWithdrawal.status.in_(('requested', 'sending', 'paid'))), AgentWithdrawal.amount)
    return earned + deposited(agent_id) - out, earned, out


def total_owed():
    return sum((max(balance(a.id)[0], Decimal(0)) for a in Agent.query.all()), Decimal(0))


def tell_profit(sp):
    """A customer paid: tell the agent what they earned. Never breaks the payment."""
    if not sp.agent_amount or sp.agent is None:
        return
    try:
        A.send_mail(sp.agent.email, f'You earned {sp.currency} {sp.agent_amount:,.0f} from {sp.tenant.name}',
                    f'Hi {sp.agent.name},\n\n{sp.tenant.name} paid for {sp.months} month(s) of {sp.plan_name or "SafeNet"}.\n'
                    f'Your profit: {sp.currency} {sp.agent_amount:,.0f}\n\nSee your balance: {A._link("agents.earnings")}\n')
    except Exception:
        log.exception('telling agent %s about %s failed', sp.agent_id, sp.reference)


def _money(text):
    """'20,000' -> Decimal(20000); None when empty; ValueError when it isn't a whole amount."""
    text = re.sub(r'[,\s]', '', str(text or ''))
    if not text:
        return None
    if not re.fullmatch(r'\d{1,8}(\.0+)?', text):
        raise ValueError(text)
    return Decimal(int(float(text)))


def _new_code(name):
    base = re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')[:24].strip('-') or 'agent'
    code, n = base, 2
    while Agent.query.filter_by(code=code).first():
        code, n = f'{base}-{n}', n + 1
    return code


def _new_username(code):
    base = code if len(code) >= 3 else f'agent-{code}'
    name, n = base, 2
    while Admin.query.filter(func.lower(Admin.username) == name).first():
        name, n = f'{base}-{n}', n + 1
    return name


def _valid_email(email):
    return len(email) <= 120 and bool(re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email))


def _email_taken(email):
    return Admin.query.filter(func.lower(Admin.email) == email).first() is not None


# ---------------------------------------------------------------- first password
def _welcome_link(admin):
    return A._link('agents.welcome', token=A._tokens('welcome').dumps({'id': admin.id, 'h': A._reset_fingerprint(admin)}))


def _invite_agent(admin):
    agent = admin.agent
    return A.send_mail(admin.email, 'You are a SafeNet agent',
                       f'Hi {agent.name},\n\nYour SafeNet agent account is ready. Choose your password here '
                       f'(the link works for {WELCOME_DAYS} days):\n{_welcome_link(admin)}\n\n'
                       f'Your username: {admin.username}\nYour link for customers: {A._link("agents.link", code=agent.code)}\n\n'
                       'Log in, set your prices, then share your link or register customers yourself.\n')


def _invite_customer(owner, agent):
    tenant = owner.tenant
    if owner.language == 'sw':
        subject, body = 'Akaunti yako ya SafeNet iko tayari', (
            f'Habari,\n\n{agent.name} amefungua akaunti ya SafeNet kwa ajili ya {tenant.name}. Chagua nenosiri lako hapa '
            f'(kiungo kinafanya kazi kwa siku {WELCOME_DAYS}):\n{_welcome_link(owner)}\n\nJina lako la kuingia: {owner.username}\n'
            f'Maswali? Mpigie {agent.name}: {agent.local_phone}\n\nKama hukuomba akaunti hii, puuza barua pepe hii.\n')
    else:
        subject, body = 'Your SafeNet account is ready', (
            f'Hello,\n\n{agent.name} opened a SafeNet account for {tenant.name}. Choose your password here '
            f'(the link works for {WELCOME_DAYS} days):\n{_welcome_link(owner)}\n\nYour username: {owner.username}\n'
            f'Questions? Call {agent.name}: {agent.local_phone}\n\nIf you did not ask for this account, ignore this email.\n')
    return A.send_mail(owner.email, subject, body)


@bp.route('/welcome/<token>', methods=['GET', 'POST'])
def welcome(token):
    """The first password of an account someone else opened (an agent, or a customer an agent registered)."""
    try:
        data = A._tokens('welcome').loads(token, max_age=WELCOME_DAYS * 86400)
    except (BadSignature, SignatureExpired):
        flash(tr('That link is invalid or has expired. Enter your email to get a new one.'), 'warning')
        return redirect(url_for('forgot_password'))
    admin = db.session.get(Admin, data.get('id'))
    if not admin or not A.hmac.compare_digest(A._reset_fingerprint(admin), str(data.get('h') or '')):
        flash(tr('You already chose your password. Log in with it, or reset it.'), 'info')
        return redirect(url_for('login'))
    form = A.ResetPasswordForm()
    if form.validate_on_submit():
        admin.set_password(form.password.data)
        admin.email_verified_at = admin.email_verified_at or datetime.utcnow()
        db.session.commit()
        flash(tr('Password saved. Log in with your username: {username}', username=admin.username), 'success')
        return redirect(url_for('login'))
    return render_template('auth/reset.html', form=form, welcome=admin)


# ---------------------------------------------------------------- public: an agent's link, and becoming an agent
@bp.route('/a/<code>')
def link(code):
    agent = by_code(code)
    business = current_user.is_authenticated and not current_user.is_agent and not current_user.is_superadmin
    if agent is None or business:             # a business already has its own prices
        return redirect(url_for('landing'))
    session['agent_code'] = agent.code
    return A.landing_page(agent)


@bp.route('/agents/apply', methods=['GET', 'POST'])
def apply():
    if current_user.is_authenticated and current_user.is_agent:
        return redirect(url_for('agents.home'))
    f = {k: re.sub(r'\s+', ' ', request.form.get(k) or '').strip() for k in ('name', 'email', 'phone', 'place', 'about')}
    errors, sent = {}, False
    if request.method == 'POST':
        A._check_csrf()
        email, phone = f['email'].lower(), A._normalize_tz_phone(f['phone'])
        if not 2 <= len(f['name']) <= 100:
            errors['name'] = tr('Enter your name.')
        if not phone:
            errors['phone'] = tr('Enter your phone number, e.g. 0712 345 678.')
        if not _valid_email(email):
            errors['email'] = tr('Enter a valid email address.')
        elif _email_taken(email):
            errors['email'] = tr('This email already has a SafeNet account. Use another email for your agent account.')
        elif Agent.query.filter(Agent.email == email, Agent.status.in_(('pending', 'active', 'suspended'))).first():
            errors['email'] = tr('We already have an application with this email. We will contact you.')
        if not request.form.get('accept'):
            errors['accept'] = tr('Accept the terms of service to continue.')
        if not errors and A._rate_limited('agentapply', f'ip:{A._client_ip()}', 5, 60):
            errors['name'] = tr('Too many tries. Please wait a while and try again.')
        if not errors:
            A._rate_hit('agentapply', f'ip:{A._client_ip()}')
            db.session.add(Agent(name=f['name'], code=_new_code(f['name']), email=email, phone=phone,
                                 place=f['place'][:120] or None, about=f['about'][:500] or None))
            _tell_platform(f'New agent application: {f["name"]}', f'{f["place"] or "-"} · 0{phone[3:]} · {email}')
            db.session.commit()
            sent = True
    return render_template('agents/apply.html', f=f, errors=errors, sent=sent)


def _tell_platform(title, body):
    """Email and alert the platform admins. Caller commits."""
    people = A._superadmins()
    for admin in people:
        A.send_mail(admin.email, title, f'{body}\n\n{A._link("agents.platform")}\n')
    A.notify(None, 'platform', (title, body), people=people)


# ---------------------------------------------------------------- the agent's pages
def _customers(agent):
    """The agent's businesses, the ones to call first on top, with what each has brought."""
    tenants = Tenant.query.filter_by(agent_id=agent.id).all()
    ids = [t.id for t in tenants] or [0]
    earned = dict(profits(agent.id).with_entities(SubscriptionPayment.tenant_id, func.sum(SubscriptionPayment.agent_amount))
                  .group_by(SubscriptionPayment.tenant_id).all())
    owners = {a.tenant_id: a for a in Admin.query.filter(Admin.tenant_id.in_(ids), Admin.role == 'owner').order_by(Admin.id.desc())}
    prices = prices_for(BillingPlan.query.all(), agent)
    order = {'grace': 0, 'expired': 1, 'trial': 2, 'active': 3}
    rows = []
    for t in tenants:
        b = A.billing_state(t)
        soon = b['state'] == 'grace' or (b['days_left'] is not None and b['state'] in ('trial', 'active') and b['days_left'] <= 5)
        rows.append(dict(t=t, owner=owners.get(t.id), b=b, soon=soon, earned=earned.get(t.id) or 0,
                         price=prices.get(t.billing_plan_id), act=_activity(t)))
    rows.sort(key=lambda r: (not r['soon'], order.get(r['b']['state'], 4), r['b']['end'] or datetime.max, -r['t'].id))
    return rows


SHOW = {'all': ('trial', 'active', 'grace', 'expired', 'suspended', 'complimentary'), 'trial': ('trial',),
        'paying': ('active', 'complimentary'), 'due': ('grace', 'expired'), 'suspended': ('suspended',)}


@bp.route('/agent')
@agent_required
def home():
    agent = current_user.agent
    all_rows = _customers(agent)
    counts = {k: sum(r['b']['state'] in v for r in all_rows) for k, v in SHOW.items()}
    show = request.args.get('show') if request.args.get('show') in SHOW else 'all'
    q = re.sub(r'\s+', ' ', request.args.get('q') or '').strip()[:64]
    rows = [r for r in all_rows if r['b']['state'] in SHOW[show] and (not q or q.lower() in ' '.join(
        x for x in (r['t'].name, r['t'].phone or '', r['owner'].username if r['owner'] else '') if x).lower()
        or q.replace(' ', '') in (r['t'].phone or '').replace(' ', ''))]
    month = dict(since=A._month_start(), until=None)
    return render_template('agents/home.html', agent=agent, rows=rows, balance=balance(agent.id)[0],
                           month=_sum(profits(agent.id, month), SubscriptionPayment.agent_amount),
                           paying=sum(r['b']['state'] == 'active' for r in all_rows), soon=sum(r['soon'] for r in all_rows),
                           total=len(all_rows), counts=counts, show=show, q=q,
                           agent_link=A._link('agents.link', code=agent.code),
                           priced=bool(agent.prices), trial_days=A.Config.TRIAL_DAYS)


@bp.route('/agent/prices', methods=['GET', 'POST'])
@agent_required
def prices():
    agent = current_user.agent
    plans = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.sort_order, BillingPlan.price).all()
    rows = {r.billing_plan_id: r for r in agent.prices}
    typed, errors = {}, {}
    if request.method == 'POST':
        A._check_csrf()
        wanted = {}
        for p in plans:
            raw = [(request.form.get(f'{k}_{p.id}') or '').strip() for k in ('price', 'yearly')]
            typed[p.id] = raw
            try:
                month, year = _money(raw[0]), _money(raw[1])
            except ValueError:
                errors[p.id] = tr('Enter whole amounts, e.g. 20000.')
                continue
            year_least = p.amount_for(12)
            if month is not None and month < p.price:
                errors[p.id] = tr('The monthly price must be at least {amount}.', amount=f'{p.price:,.0f}')
            elif year is not None and year < year_least:
                errors[p.id] = tr('The yearly price must be at least {amount}.', amount=f'{year_least:,.0f}')
            elif (month or 0) > max(p.price * TOO_HIGH, 100000) or (year or 0) > max(year_least * TOO_HIGH, 1200000):
                errors[p.id] = tr('That price looks too high. Check the zeros.')
            else:
                wanted[p.id] = (month, year)
        if not errors:
            for p in plans:
                month, year = wanted[p.id]
                row = rows.get(p.id)
                if (month is None or month == p.price) and year is None:      # SafeNet's own price
                    if row:
                        db.session.delete(row)
                    continue
                if row is None:
                    row = AgentPrice(agent_id=agent.id, billing_plan_id=p.id)
                    db.session.add(row)
                row.price, row.price_yearly = month if month is not None else p.price, year
            db.session.commit()
            flash(tr('Prices saved. Your customers pay them from their next payment.'), 'success')
            return redirect(url_for('agents.prices'))
    return render_template('agents/prices.html', agent=agent, plans=plans, rows=rows, typed=typed, errors=errors,
                           prices=prices_for(plans, agent))


@bp.route('/agent/customers/new', methods=['GET', 'POST'])
@agent_required
def new_customer():
    """Register a business for a customer. They choose their own password from an email; the agent never sees it."""
    agent = current_user.agent
    f = {k: re.sub(r'\s+', ' ', request.form.get(k) or '').strip() for k in ('business', 'username', 'email', 'phone')}
    errors = {}
    if request.method == 'POST':
        A._check_csrf()
        business, email = f['business'], f['email'].lower()
        phone = A._normalize_tz_phone(f['phone'])
        if not 2 <= len(business) <= 100:
            errors['business'] = tr('Enter the business name.')
        if not phone:
            errors['phone'] = tr('Enter their phone number, e.g. 0712 345 678.')
        if not re.fullmatch(r'[a-zA-Z0-9_.-]{3,64}', f['username']):
            errors['username'] = tr('Use letters, numbers, dots, hyphens and underscores only (at least 3).')
        elif Admin.query.filter(func.lower(Admin.username) == f['username'].lower()).first():
            errors['username'] = tr('That username is taken.')
        if not _valid_email(email):
            errors['email'] = tr('Enter a valid email address.')
        elif _email_taken(email):
            errors['email'] = tr('This email already has a SafeNet account.')
        if not errors and A._rate_limited('agentcustomer', f'agent:{agent.id}', CUSTOMERS_PER_DAY, 1440):
            errors['business'] = tr('You can register {n} customers a day. Try again tomorrow.', n=CUSTOMERS_PER_DAY)
        if not errors:
            A._rate_hit('agentcustomer', f'agent:{agent.id}')
            tenant = Tenant(name=business, slug=A._unique_slug(business), status='trial', phone='0' + phone[3:], agent_id=agent.id,
                            trial_ends_at=datetime.utcnow() + timedelta(days=A.Config.TRIAL_DAYS))
            A.refresh_service_until(tenant)
            db.session.add(tenant)
            db.session.flush()
            owner = Admin(username=f['username'], email=email, tenant_id=tenant.id, role='owner', language=current_user.language or 'en')
            owner.set_password(A.secrets.token_urlsafe(24))
            db.session.add(owner)
            db.session.commit()
            if _invite_customer(owner, agent) is False:
                flash(tr('{business} is registered, but the email could not be sent. Use "Send the link again" in the list.',
                         business=tenant.name), 'warning')
            else:
                flash(tr('{business} is registered. We sent {email} a link to choose a password.', business=tenant.name, email=email), 'success')
            return redirect(url_for('agents.home'))
    return render_template('agents/customer.html', agent=agent, f=f, errors=errors, trial_days=A.Config.TRIAL_DAYS)


def _activity(tenant):
    """How a customer's Wi-Fi is doing, without its money: sites, guests online now, sales this month, the last sale."""
    now = datetime.utcnow()
    sites = A.tenant_sites(tenant.id)
    online = A._site_filters(tenant.id, None)['sessions'](A.RadAcct.query.filter(
        A.RadAcct.acctstoptime.is_(None), func.coalesce(A.RadAcct.acctupdatetime, A.RadAcct.acctstarttime)
        >= now - timedelta(minutes=A.LIVE_STALE_MINUTES))).count()
    online += sum(len(A.json.loads(x.ruijie_clients)) for x in sites
                  if x.ruijie_clients and x.ruijie_clients_at and (now - x.ruijie_clients_at).total_seconds() < 300)
    paid = A.Payment.query.filter(A.Payment.tenant_id == tenant.id, A.Payment.status == 'paid')
    last = paid.with_entities(func.max(A.Payment.paid_at)).scalar()
    return {'sites': sites, 'online': online, 'sales_month': paid.filter(A.Payment.paid_at >= A._month_start()).count(),
            'last_sale': last}


def _devices(tenant):
    """The customer's equipment and whether it is reaching SafeNet."""
    now, out = datetime.utcnow(), []
    for gw in A.Gateway.query.filter_by(tenant_id=tenant.id).order_by(A.Gateway.name):
        out.append({'name': gw.name, 'kind': tr('SafeNet gateway'), 'last': gw.last_seen_at,
                    'state': A._device_state(gw.last_seen_at, now) if gw.is_active else 'offline'})
    for r in A.Router.query.filter_by(tenant_id=tenant.id).order_by(A.Router.name):
        out.append({'name': r.name, 'kind': 'MikroTik' if r.vendor == 'mikrotik' else tr('Router'), 'last': r.last_handshake_at,
                    'state': A._device_state(r.last_handshake_at, now) if r.is_active else 'offline'})
    for s in A.tenant_sites(tenant.id):
        if s.wifidog_enabled:
            out.append({'name': s.name, 'kind': tr('Access points'), 'last': s.wifidog_seen_at, 'state': A._device_state(s.wifidog_seen_at, now)})
        if s.ruijie_ready:
            seen = s.ruijie_clients_at
            out.append({'name': s.name, 'kind': 'Reyee', 'last': seen,
                        'state': 'online' if seen and (now - seen).total_seconds() < 900 else 'degraded' if seen else 'offline'})
        if getattr(s, 'omada_site_id', None):
            out.append({'name': s.name, 'kind': 'Omada', 'last': None, 'state': None})
    return out


def _mine(tid):
    return Tenant.query.filter_by(id=tid, agent_id=current_user.agent.id).first_or_404()


def can_extend(tenant):
    """An agent may give more trial days once, to a customer that has never paid."""
    return (tenant.agent_trial_extended_at is None and tenant.paid_until is None and tenant.status in ('trial', 'active')
            and A.billing_state(tenant)['state'] in ('trial', 'grace', 'expired')
            and not SubscriptionPayment.query.filter_by(tenant_id=tenant.id, status='paid').count())


@bp.route('/agent/customers/<int:tid>')
@agent_required
def customer(tid):
    agent, tenant = current_user.agent, _mine(tid)
    owner = Admin.query.filter_by(tenant_id=tenant.id, role='owner').order_by(Admin.id).first()
    payments = SubscriptionPayment.query.filter_by(tenant_id=tenant.id).order_by(SubscriptionPayment.id.desc()).limit(24).all()
    earned = _sum(profits(agent.id).filter(SubscriptionPayment.tenant_id == tenant.id), SubscriptionPayment.agent_amount)
    phone = A._normalize_tz_phone(tenant.phone or '')
    return render_template('agents/customer_view.html', agent=agent, t=tenant, owner=owner, b=A.billing_state(tenant), whatsapp=phone,
                           price=prices_for([tenant.billing_plan], agent).get(tenant.billing_plan_id), earned=earned,
                           payments=payments, act=_activity(tenant), devices=_devices(tenant), can_extend=can_extend(tenant),
                           extra_days=TRIAL_EXTRA_DAYS, vouchers=A.Voucher.query.filter_by(tenant_id=tenant.id).count())


@bp.route('/agent/customers/<int:tid>/remind', methods=['POST'])
@agent_required
def remind(tid):
    """Remind the owner to pay: email and an alert in their app (not more than once a day)."""
    A._check_csrf()
    agent, tenant = current_user.agent, _mine(tid)
    owner = Admin.query.filter_by(tenant_id=tenant.id, role='owner').order_by(Admin.id).first_or_404()
    b = A.billing_state(tenant)
    if b['state'] in ('complimentary', 'suspended'):
        abort(400)
    if A._rate_limited('agentremind', f'tenant:{tenant.id}', 1, 1440):
        flash(tr('{business} was reminded today already.', business=tenant.name), 'info')
        return redirect(url_for('agents.customer', tid=tenant.id))
    A._rate_hit('agentremind', f'tenant:{tenant.id}')
    when = b['end'].strftime('%d %b %Y') if b['end'] else ''
    ended = b['state'] in ('grace', 'expired')
    who = agent.name
    A.notify(tenant.id, 'billing', {
        'en': ('Your SafeNet plan has ended' if ended else 'Time to renew your SafeNet plan',
               f'{who} reminds you to pay for SafeNet{" (it ended on " + when + ")" if ended and when else " before " + when if when else ""}, '
               'so your Wi-Fi keeps working.'),
        'sw': ('Kifurushi chako cha SafeNet kimeisha' if ended else 'Lipia kifurushi chako cha SafeNet',
               f'{who} anakukumbusha kulipia SafeNet{" (kiliisha " + when + ")" if ended and when else " kabla ya " + when if when else ""}, '
               'ili Wi-Fi iendelee kufanya kazi.')}, link='billing')
    A.send_mail(owner.email, f'Renew SafeNet for {tenant.name}',
                f'{who}, your SafeNet agent, reminds you to pay for SafeNet for {tenant.name}'
                f'{" (it ended on " + when + ")" if ended and when else " before " + when if when else ""}.\n\n'
                f'Pay here: {A._link("billing")}\n\nQuestions? Call {who}: {agent.local_phone}\n')
    db.session.commit()
    flash(tr('We reminded {business} by email and in their app.', business=tenant.name), 'success')
    return redirect(url_for('agents.customer', tid=tenant.id))


@bp.route('/agent/customers/<int:tid>/extend', methods=['POST'])
@agent_required
def extend_trial(tid):
    """Give a customer who hasn't paid yet more free days, once."""
    A._check_csrf()
    agent, tenant = current_user.agent, _mine(tid)
    if not can_extend(tenant):
        flash(tr('The trial can be extended once, and only before the first payment.'), 'danger')
        return redirect(url_for('agents.customer', tid=tenant.id))
    now = datetime.utcnow()
    tenant.status = 'trial'
    tenant.trial_ends_at = max(tenant.trial_ends_at or now, now) + timedelta(days=TRIAL_EXTRA_DAYS)
    tenant.agent_trial_extended_at = now
    tenant.billing_notice = None
    A.refresh_service_until(tenant)
    A.notify(None, 'platform', (f'Agent {agent.name} extended a trial',
                                f'{tenant.name}: {TRIAL_EXTRA_DAYS} more days, to {tenant.trial_ends_at:%d %b %Y}.'), people=A._superadmins())
    db.session.commit()
    log.info('agent %s extended the trial of tenant %s to %s', agent.id, tenant.id, tenant.trial_ends_at)
    flash(tr('{business} has {n} more free days, to {date}.', business=tenant.name, n=TRIAL_EXTRA_DAYS,
             date=tenant.trial_ends_at.strftime('%d %b %Y')), 'success')
    return redirect(url_for('agents.customer', tid=tenant.id))


@bp.route('/agent/customers/<int:tid>/link', methods=['POST'])
@agent_required
def resend_link(tid):
    A._check_csrf()
    agent = current_user.agent
    tenant = Tenant.query.filter_by(id=tid, agent_id=agent.id).first_or_404()
    owner = Admin.query.filter_by(tenant_id=tenant.id, role='owner').order_by(Admin.id).first_or_404()
    if owner.email_verified_at:
        flash(tr('{business} has already chosen a password.', business=tenant.name), 'info')
    elif A._rate_limited('mail', f'to:{owner.email.lower()}', 3, 60):
        flash(tr('Too many tries. Please wait a while and try again.'), 'danger')
    else:
        A._rate_hit('mail', f'to:{owner.email.lower()}')
        if _invite_customer(owner, agent) is False:
            flash(tr('The email could not be sent. Please try again later.'), 'danger')
        else:
            flash(tr('We sent the link again to {email}.', email=owner.email), 'success')
    return redirect(request.form.get('back') == 'customer' and url_for('agents.customer', tid=tenant.id) or url_for('agents.home'))


@bp.route('/agent/earnings')
@agent_required
def earnings():
    agent = current_user.agent
    for w in AgentWithdrawal.query.filter_by(agent_id=agent.id, status='sending').limit(5):
        refresh_withdrawal(w)
    db.session.commit()
    pf = A._day_period()
    left, earned, out = balance(agent.id)
    inside = profits(agent.id, pf)
    fee = A._withdraw_fee('mobile') or Decimal(0)
    least = A._min_withdrawal('mobile')
    for d in WalletDeposit.query.filter_by(agent_id=agent.id, status='pending').limit(3):
        A._refresh_deposit(d.reference)
    short = max(int(least + fee - left), 0)          # what to add to make the smallest withdrawal
    return render_template('agents/earnings.html', agent=agent, pf=pf, balance=left, earned=earned, out=out,
                           short=short, add=max(short, DEPOSIT_LEAST) if short else DEPOSIT_LEAST, deposit_least=DEPOSIT_LEAST,
                           deposit_most=A.DEPOSIT_MAX, deposited=deposited(agent.id), ready=A.paylib.is_ready(A._platform_account()),
                           deposits=WalletDeposit.query.filter_by(agent_id=agent.id).order_by(WalletDeposit.id.desc()).limit(20).all(),
                           within=_sum(inside, SubscriptionPayment.agent_amount),
                           payments=inside.order_by(SubscriptionPayment.paid_at.desc()).limit(500 if pf['on'] else 100).all(),
                           withdrawals=AgentWithdrawal.query.filter(AgentWithdrawal.agent_id == agent.id, *A._within(pf, AgentWithdrawal.created_at))
                           .order_by(AgentWithdrawal.id.desc()).limit(100).all(),
                           fee=fee, least=least, most=max(int(left - fee), 0))


@bp.route('/agent/withdraw', methods=['POST'])
@agent_required
def withdraw():
    A._check_csrf()
    back = redirect(url_for('agents.earnings'))
    key = f'admin:{current_user.id}'
    if A._rate_limited('wdpass', key, 5, 15):
        flash(tr('Too many wrong passwords. Please wait 15 minutes and try again.'), 'danger')
        return back
    if not current_user.check_password(request.form.get('password') or ''):
        A._rate_hit('wdpass', key)
        flash(tr('Your password is not right.'), 'danger')
        return back
    try:
        amount = _money(request.form.get('amount')) or Decimal(0)
    except ValueError:
        amount = Decimal(0)
    fee, least = A._withdraw_fee('mobile') or Decimal(0), A._min_withdrawal('mobile')
    agent = Agent.query.filter_by(id=current_user.agent_id).with_for_update().populate_existing().one()    # one at a time
    most = max(int(balance(agent.id)[0] - fee), 0)
    if amount < least or amount > most:
        db.session.rollback()
        flash(tr('Enter an amount from {least} to {most}.', least=f'{least:,}', most=f'{most:,}') if most >= least else
              tr('You can withdraw once your balance is at least {amount}.', amount=f'{least + fee:,.0f}'), 'danger')
        return back
    db.session.add(AgentWithdrawal(agent_id=agent.id, amount=amount + fee, fee_charged=fee, phone=agent.phone))
    _tell_platform(f'Agent withdrawal: {agent.name}, TZS {amount:,.0f}', f'To {agent.local_phone}. Send it in Platform: Agents.')
    db.session.commit()
    A.send_mail(agent.email, f'Withdrawal requested: TZS {amount:,.0f}',
                f'Hi {agent.name},\n\nYou asked to withdraw TZS {amount:,.0f} to {agent.local_phone}. We will tell you when it is sent.\n'
                'If this was not you, change your password now and call SafeNet.\n')
    flash(tr('Withdrawal of {amount} requested. SafeNet will send it to {phone}.', amount=f'TZS {amount:,.0f}', phone=agent.local_phone), 'success')
    return back


@bp.route('/agent/deposit', methods=['POST'])
@agent_required
def deposit():
    """Add money to the balance by mobile money, e.g. the little that is missing for a withdrawal."""
    A._check_csrf()
    agent = current_user.agent
    d, amount, problem = A._start_deposit(None, request.form.get('amount'), request.form.get('phone') or agent.phone,
                                          agent=agent, least=DEPOSIT_LEAST)
    if problem:
        flash(problem, 'danger')
        return redirect(url_for('agents.earnings') + '#deposit')
    return redirect(url_for('agents.deposit_wait', reference=d.reference))


def _my_deposit(reference):
    return WalletDeposit.query.filter_by(reference=reference, agent_id=current_user.agent_id).first_or_404()


@bp.route('/agent/deposits/<reference>')
@agent_required
def deposit_wait(reference):
    return render_template('agents/deposit_wait.html', d=_my_deposit(reference))


@bp.route('/agent/deposits/<reference>/status')
@agent_required
def deposit_status(reference):
    d = A._refresh_deposit(_my_deposit(reference).reference)
    return {'status': d.status, 'message': d.message or '', 'balance': f'TZS {balance(d.agent_id)[0]:,.0f}'}


# ---------------------------------------------------------------- sending agents their money (the platform admin)
def _settle(w, status, reference=None, note=None):
    """Paid or rejected: tell the agent. Caller commits."""
    w.status, w.processed_at = status, datetime.utcnow()
    w.reference, w.note = (reference or w.reference or '')[:64] or None, (note or '')[:255] or None
    if status == 'paid':
        w.payout_error = None
        text = f'TZS {w.sent_amount:,.0f} of your agent profit has been sent to {w.phone}. Ref {w.reference or "-"}.'
        A.send_sms_async(w.phone, f'SafeNet: {text}')
    else:
        text = f'Your withdrawal of TZS {w.sent_amount:,.0f} was not approved{": " + w.note if w.note else ""}. It is back in your balance.'
    A.send_mail(w.agent.email, f'Withdrawal {status}', f'Hi {w.agent.name},\n\n{text}\n')


def _payout_state(w, data):
    """What Snippe says about a payout, onto the withdrawal. Caller commits."""
    status = str((data or {}).get('status') or '').lower()
    if not status:
        return
    w.payout_status = status.upper()[:16]
    if status in snippe.PAYOUT_DONE:
        _settle(w, 'paid', reference=w.payout_id or w.payout_ref)
    elif status in snippe.PAYOUT_FAILED:             # back in the queue, with a fresh reference for the next try
        w.status, w.payout_error = 'requested', f"Snippe: payout {(data or {}).get('failure_reason') or status}"[:255]
        w.payout_ref = w.payout_id = w.payout_fee = None
        _tell_platform(f'Agent payout failed: {w.agent.name}', f'TZS {w.sent_amount:,.0f}: {w.payout_error}')


def refresh_withdrawal(w):
    if w is None or w.status != 'sending':
        return
    if not w.payout_id:
        if w.processed_at and datetime.utcnow() - w.processed_at > timedelta(minutes=5):     # the server stopped while sending
            w.status, w.payout_error = 'requested', 'No clear answer from Snippe. Press "Send" again: it is never paid twice.'
        return
    try:
        _payout_state(w, snippe.get_payout(w.payout_id, A._platform_snippe_creds()))
    except snippe.SnippeError as e:
        log.warning('agent payout %s check failed: %s', w.payout_ref, e)


def _sent(w, tx):
    w.status, w.payout_error = 'sending', None
    w.payout_id = str(tx.get('reference') or '')[:64] or None
    w.payout_fee = Decimal(str(((tx.get('fees') or {}).get('value')) or 0))
    w.processed_by_id = current_user.id
    _payout_state(w, {**tx, 'status': tx.get('status') or 'pending'})


def _send(wid):
    """Send a withdrawal through Snippe. Returns why it wasn't sent, or None. The reference is Snippe's idempotency key
    and is saved before asking, so when the answer is lost the next try finds that payout instead of paying twice."""
    creds = A._platform_snippe_creds()
    if not snippe.is_configured(creds):
        return "Add SafeNet's Snippe keys in Platform: Billing first, or pay it by hand."
    w = AgentWithdrawal.query.filter_by(id=wid).with_for_update().populate_existing().first_or_404()
    if w.status != 'requested':
        db.session.rollback()
        return 'It was already handled.'
    if w.sent_amount < A.SNIPPE_PAYOUT_MIN:
        db.session.rollback()
        return f'Snippe sends at least {A.SNIPPE_PAYOUT_MIN:,}. Pay it by hand.'
    retry = bool(w.payout_ref)
    w.payout_ref = w.payout_ref or f'AG{w.id}X{A.secrets.token_hex(3).upper()}'
    w.status, w.processed_at = 'sending', datetime.utcnow()      # nobody else can send it meanwhile
    db.session.commit()
    back = lambda error, keep: AgentWithdrawal.query.filter_by(id=wid).update(
        {'status': 'requested', 'payout_error': error[:255], **({} if keep else {'payout_ref': None})})
    try:
        if retry:
            since = (w.created_at - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S')
            found, _complete = snippe.list_payouts(creds, since)
            tx = next((x for x in found if (x.get('metadata') or {}).get('order_reference') == w.payout_ref), None)
            if tx:
                _sent(w, tx)
                db.session.commit()
                return None
        tx = snippe.create_payout(w.sent_amount, w.payout_ref, creds, w.agent.name, phone=w.phone, narration='SafeNet agent profit',
                                  webhook_url=A._link('snippe_webhook') if creds.webhook_key else None)
    except snippe.SnippeError as e:
        db.session.rollback()
        refused = bool(re.match(r'4\d\d\b', str(e))) and 'already used' not in str(e) and not str(e).startswith(('408', '409', '429'))
        back(f'Snippe: {e}', keep=not refused)
        db.session.commit()
        log.warning('agent payout %s: %s', wid, e)
        return f'Snippe: {e}' + ('' if refused else ' It is not certain whether the money left. Press "Send" again: it first '
                                 'looks for this payout at Snippe, so it is never paid twice.')
    except Exception:
        db.session.rollback()
        back('No clear answer from Snippe. Press "Send" again: it is never paid twice.', keep=True)
        db.session.commit()
        raise
    _sent(w, tx)
    db.session.commit()
    return None


@bp.route('/platform/agents')
@login_required
@superadmin_required
def platform():
    for w in AgentWithdrawal.query.filter_by(status='sending').limit(20):
        refresh_withdrawal(w)
    db.session.commit()
    agents = Agent.query.order_by(Agent.name).all()
    count = dict(db.session.query(Tenant.agent_id, func.count()).filter(Tenant.agent_id.isnot(None)).group_by(Tenant.agent_id).all())
    money = {a.id: balance(a.id) for a in agents}
    return render_template('platform/agents.html', agents=[a for a in agents if a.status in ('active', 'suspended')],
                           asking=[a for a in agents if a.status == 'pending'], count=count, money=money,
                           owed=sum((m[0] for m in money.values()), Decimal(0)),
                           waiting=AgentWithdrawal.query.filter(AgentWithdrawal.status.in_(('requested', 'sending'))).order_by(AgentWithdrawal.id).all(),
                           done=AgentWithdrawal.query.filter(AgentWithdrawal.status.in_(('paid', 'rejected'))).order_by(AgentWithdrawal.id.desc()).limit(50).all(),
                           can_send=A._payouts_ready('snippe'), apply_link=A._link('agents.apply'))


def _open_login(agent):
    """Approve: the agent's login, with a link by email to choose the password. Returns the problem, or None. Commits."""
    if _email_taken(agent.email.lower()):
        return f'{agent.email} already has a SafeNet account. Give the agent another email first.'
    agent.status, agent.approved_at = 'active', datetime.utcnow()
    admin = Admin(username=_new_username(agent.code), email=agent.email, role='agent', agent_id=agent.id, tenant_id=None)
    admin.set_password(A.secrets.token_urlsafe(24))
    db.session.add(admin)
    db.session.commit()
    if _invite_agent(admin) is False:
        flash(f'The email to {agent.email} could not be sent: copy the link below and send it to them yourself.', 'warning')
    return None


@bp.route('/platform/agents/add', methods=['POST'])
@login_required
@superadmin_required
def platform_add():
    A._check_csrf()
    name, email = re.sub(r'\s+', ' ', request.form.get('name') or '').strip(), (request.form.get('email') or '').strip().lower()
    phone = A._normalize_tz_phone(request.form.get('phone') or '')
    problem = ('Enter the name.' if not 2 <= len(name) <= 100 else 'Enter a valid email address.' if not _valid_email(email) else
               'Enter a valid mobile money number, e.g. 0712 345 678.' if not phone else
               'That email is already an agent or has applied.' if Agent.query.filter(Agent.email == email, Agent.status != 'rejected').first() else None)
    if not problem:
        agent = Agent(name=name, code=_new_code(name), email=email, phone=phone, place=(request.form.get('place') or '').strip()[:120] or None)
        db.session.add(agent)
        db.session.flush()
        problem = _open_login(agent)
        if not problem:
            flash(f'{name} is an agent now.', 'success')
            return redirect(url_for('agents.platform_agent', aid=agent.id))
        db.session.rollback()
    flash(problem, 'danger')
    return redirect(url_for('agents.platform'))


@bp.route('/platform/agents/<int:aid>', methods=['GET', 'POST'])
@login_required
@superadmin_required
def platform_agent(aid):
    agent = db.get_or_404(Agent, aid)
    login = Admin.query.filter_by(agent_id=agent.id, role='agent').first()
    if request.method == 'POST':
        A._check_csrf()
        return _platform_action(agent, login, request.form.get('action')) or redirect(url_for('agents.platform_agent', aid=agent.id))
    plans = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.sort_order, BillingPlan.price).all()
    return render_template('platform/agent.html', agent=agent, login=login, money=balance(agent.id), rows=_customers(agent),
                           plans=plans, prices=prices_for(plans, agent), agent_link=A._link('agents.link', code=agent.code),
                           welcome_link=_welcome_link(login) if login and not login.email_verified_at else None,
                           free=Tenant.query.filter(Tenant.agent_id.is_(None)).order_by(Tenant.name).all(),
                           payments=profits(agent.id).order_by(SubscriptionPayment.paid_at.desc()).limit(100).all())


def _platform_action(agent, login, action):
    if action == 'approve' and agent.status in ('pending', 'rejected') and login is None:
        problem = _open_login(agent)
        flash(problem or f'{agent.name} is an agent now.', 'danger' if problem else 'success')
    elif action == 'reject' and agent.status == 'pending':
        agent.status = 'rejected'
        db.session.commit()
        A.send_mail(agent.email, 'Your SafeNet agent application', f'Hi {agent.name},\n\nThank you for your interest. '
                    'We cannot take you as a SafeNet agent at the moment.\n')
        flash(f'{agent.name}: application rejected.', 'info')
        return redirect(url_for('agents.platform'))
    elif action == 'suspend' and agent.status == 'active':
        agent.status = 'suspended'
        db.session.commit()
        flash(f'{agent.name} is suspended: they cannot log in, and their customers pay SafeNet\'s own prices.', 'success')
    elif action == 'activate' and agent.status == 'suspended':
        agent.status = 'active'
        db.session.commit()
        flash(f'{agent.name} is active again, with their prices.', 'success')
    elif action == 'invite' and login is not None:
        ok = _invite_agent(login) if not login.email_verified_at else None
        flash('The agent already chose a password; they can use "Forgot password".' if ok is None else
              f'Link sent to {login.email}.' if ok is not False else 'The email could not be sent: copy the link and send it yourself.',
              'success' if ok else 'warning')
    elif action == 'save':
        name, email = re.sub(r'\s+', ' ', request.form.get('name') or '').strip(), (request.form.get('email') or '').strip().lower()
        code = (request.form.get('code') or '').strip().lower()
        phone = A._normalize_tz_phone(request.form.get('phone') or '')
        other = Admin.query.filter(func.lower(Admin.email) == email, Admin.id != (login.id if login else 0)).first()
        problem = ('Enter the name.' if not 2 <= len(name) <= 100 else 'Enter a valid email address.' if not _valid_email(email) else
                   'Another SafeNet account uses that email.' if other else
                   'Enter a valid mobile money number.' if not phone else
                   'The link name can have small letters, numbers and hyphens (2 to 32).' if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,31}', code) else
                   'Another agent uses that link name.' if Agent.query.filter(Agent.code == code, Agent.id != agent.id).first() else None)
        if problem:
            flash(problem, 'danger')
            return None
        old = agent.phone
        agent.name, agent.email, agent.code, agent.phone = name, email, code, phone
        agent.place = (request.form.get('place') or '').strip()[:120] or None
        agent.note = (request.form.get('note') or '').strip()[:255] or None
        if login:
            login.email = email
        db.session.commit()
        if old != phone and login:                       # the profit goes to this phone
            for number in (old, phone):
                A.send_sms_async(number, f'SafeNet: the agent phone of {name} is now 0{phone[3:]}. Profit is sent there.')
        flash('Saved.', 'success')
    elif action in ('assign', 'release'):
        tenant = db.get_or_404(Tenant, request.form.get('tenant_id', type=int))
        if action == 'assign' and tenant.agent_id is None and agent.status == 'active':
            tenant.agent_id = agent.id
            flash(f'{tenant.name} is now {agent.name}\'s customer: it pays the agent\'s prices from its next payment.', 'success')
        elif action == 'release' and tenant.agent_id == agent.id:
            tenant.agent_id = None
            flash(f'{tenant.name} no longer has an agent: it pays SafeNet\'s own prices. Profit already earned stays with {agent.name}.', 'success')
        else:
            abort(400)
        db.session.commit()
    else:
        abort(400)
    log.info('agent %s: %s by %s', agent.code, action, current_user.username)
    return None


@bp.route('/platform/agents/withdrawals/<int:wid>', methods=['POST'])
@login_required
@superadmin_required
def platform_withdrawal(wid):
    A._check_csrf()
    action, back = request.form.get('action'), redirect(url_for('agents.platform') + '#withdrawals')
    if action == 'send':
        problem = _send(wid)
        flash(problem or 'The money is on its way to the agent.', 'danger' if problem else 'success')
        return back
    w = AgentWithdrawal.query.filter_by(id=wid).with_for_update().populate_existing().first_or_404()
    if action == 'check' and w.status == 'sending':
        refresh_withdrawal(w)
        db.session.commit()
        flash({'paid': 'The payout went through.', 'requested': f'It did not go through ({w.payout_error}).'}.get(w.status, 'Still being sent.'), 'info')
        return back
    if w.status != 'requested' or action not in ('paid', 'reject'):
        db.session.rollback()
        flash('It was already handled.', 'warning')
        return back
    if w.payout_ref:                  # Snippe never gave a clear answer about it
        db.session.rollback()
        flash('Snippe may already have sent this one. Press "Send" first: it looks for the payout there and never pays twice.', 'danger')
        return back
    if action == 'paid':
        reference = (request.form.get('reference') or '').strip()
        if not reference:
            db.session.rollback()
            flash('Enter the reference of the payment you made.', 'danger')
            return back
        w.amount, w.fee_charged = w.sent_amount, Decimal(0)         # no payout fee when it's paid by hand
        w.processed_by_id = current_user.id
        _settle(w, 'paid', reference=reference)
        flash(f'{w.agent.name}: marked as paid.', 'success')
    else:
        w.processed_by_id = current_user.id
        _settle(w, 'rejected', note=(request.form.get('note') or '').strip())
        flash(f'{w.agent.name}: rejected; the amount is back in their balance.', 'info')
    db.session.commit()
    return back
