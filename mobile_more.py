"""More of the mobile app's API: what the app used to open as web pages, for its own screens.

The SafeNet plan and its payment, withdrawals with the SMS code, customer accounts, sessions and the login log, making up
for an outage, the login page design and free trial, payment settings, setting up equipment (Omada, UniFi, WiFiDog,
RADIUS access points, Reyee, MikroTik and other routers, gateway boxes), the guides, and a forgotten password.

Changes run the dashboard's own page functions (see _web), so the app and the web always follow the same rules.
"""
import base64
import html
import io
import re
from datetime import datetime
from html.parser import HTMLParser

from flask import abort, current_app, g, get_template_attribute, jsonify, render_template, request, session
from flask_login import current_user
from sqlalchemy import desc, or_
from werkzeug.datastructures import FileStorage, ImmutableMultiDict, MultiDict

import agents
import mobile_api as M
from i18n import tr
from mobile_api import _err, _iso, _money, _need_login, _no_viewer, _site_name, bp
from models import (db, BillingPlan, Nas, OutageCredit, Plan, RadAcct, RadCheck, RadPostAuth, RadUser, Router, Site,
                    SubscriptionPayment, Gateway, Withdrawal)

PER_PAGE = 30


class _App:
    """The app module, looked up when used (mobile_api.init sets it; tests replace its functions)."""
    def __getattr__(self, name):
        return getattr(M.A, name)


A = _App()


def _body():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}


def _form(d, keys=None, switches=()):
    """JSON as a web form: text as it is, lists repeated, switches on = '1' and off = missing."""
    out = MultiDict()
    for k, v in d.items():
        if keys is not None and k not in keys:
            continue
        if k in switches or isinstance(v, bool):
            if v and v not in ('0', 'false'):
                out[k] = '1'
        elif isinstance(v, list):
            out.setlist(k, [str(x)[:200] for x in v[:2000]])
        elif v is not None:
            out[k] = str(v)[:4000]
    return out


def _as_form(form, files=None):
    """The rest of this request sees `form` as if the dashboard had posted it. The token signed the request in, so no
    CSRF check is needed (browsers can't send it by themselves)."""
    request.__dict__['form'] = ImmutableMultiDict(form)
    request.__dict__['files'] = ImmutableMultiDict(files or {})
    g.csrf_valid = True


def _web(view, form, files=None, **args):
    """Run a dashboard page's POST. Returns (level, message, response): the level is the worst of what it said:
    danger, warning, info or success; '' when it said nothing."""
    _as_form(form, files)
    session.pop('_flashes', None)
    resp = current_app.make_response(view(**args))
    said = session.pop('_flashes', [])
    session.modified = False                       # the app has no cookies
    level = next((k for k in ('danger', 'warning', 'info', 'success') if any(c == k for c, _ in said)), '')
    return level, ' '.join(str(m) for _, m in said), resp


def _answer(level, message, **more):
    if level == 'danger':
        return _err(message, 400)
    return jsonify(ok=level != 'warning', level=level, message=message, **more)


def _problems(form):
    """A web form's problems, one per field (None when it is fine)."""
    if form.validate():
        return None
    fields = {k: str(v[0]) for k, v in form.errors.items() if v}
    first = next(iter(form.errors))
    label = str(getattr(getattr(form, first, None), 'label', None).text if getattr(form, first, None) is not None else '')
    return jsonify(error=f'{label}: {fields[first]}' if label else fields[first], fields=fields), 400


def _business_wide():
    """A partner limited to one site doesn't see the whole business."""
    if current_user.is_viewer and current_user.site_id:
        abort(403)


def _page():
    return max(request.args.get('page', 1, type=int), 1)


# ---------------------------------------------------------------- the SafeNet plan
def _plan_payment(sp):
    return {'reference': sp.reference, 'plan': sp.plan_name, 'months': sp.months, 'amount': _money(sp.amount), 'sms': _money(sp.sms_amount),
            'balance': _money(sp.balance_amount), 'fee': _money(sp.fee_amount), 'pays': _money(sp.pushed), 'currency': sp.currency,
            'phone': sp.phone, 'status': sp.status, 'message': sp.message, 'by_safenet': sp.method == 'manual',
            'created': _iso(sp.created_at), 'starts': _iso(sp.period_start), 'ends': _iso(sp.period_end)}


@bp.route('/api/m/billing')
def plan_billing():
    _need_login()
    _business_wide()
    tenant = A.current_tenant()
    st = A.billing_state(tenant)
    plans = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.sort_order, BillingPlan.price).all()
    agent = agents.selling(tenant.agent)
    prices = agents.prices_for(plans + [tenant.billing_plan], agent)
    account = A._platform_account()
    sms_count, sms_amount, _ = A._unbilled_sms(tenant.id)
    phone = A._normalize_tz_phone(tenant.phone or '')
    mine = st['plan']
    history = SubscriptionPayment.query.filter_by(tenant_id=tenant.id).order_by(SubscriptionPayment.id.desc()).limit(24)
    return jsonify(
        state=st['state'], ends=_iso(st['end']), days_left=st['days_left'], service_until=_iso(st['service_until']),
        ever_paid=bool(tenant.paid_until), currency=mine.currency if mine else 'TZS',
        plan={'id': mine.id, 'name': mine.name, 'monthly': _money(prices[mine.id].monthly)} if mine else None,
        agent={'name': agent.name, 'phone': agent.phone} if agent else None,
        can_pay=current_user.has_role('owner'), ready=A.paylib.is_ready(account), months=list(A.BILLING_MONTHS),
        plans=[{'id': p.id, 'name': p.name, 'about': p.description, 'currency': p.currency, 'monthly': _money(prices[p.id].monthly),
                'amounts': {str(m): _money(prices[p.id].amount_for(m)) for m in A.BILLING_MONTHS},
                'customers': p.max_customers, 'routers': p.max_routers, 'sites': p.max_sites, 'staff': p.max_staff} for p in plans],
        phone=A.portal_ui.local_phone(phone) if phone else '', balance=_money(max(A.tenant_balance(tenant.id)[0], 0)),
        sms_due={'count': sms_count, 'amount': _money(sms_amount)}, least_push=_money(A.BILLING_MIN_PUSH),
        fee_percent=float(A.Config.SNIPPE_FEE_PERCENT) if account.provider == 'snippe' else 0,
        history=[_plan_payment(p) for p in history])


@bp.route('/api/m/billing/pay', methods=['POST'])
def plan_pay():
    _need_login('owner')
    level, message, resp = _web(A.billing_pay, _form(_body(), ('plan_id', 'months', 'phone', 'use_balance'), ('use_balance',)))
    ref = re.search(r'/billing/payments/(\w+)', resp.headers.get('Location') or '')
    if ref:
        return jsonify(_plan_payment(A.scoped(SubscriptionPayment).filter_by(reference=ref.group(1)).first_or_404()))
    if level != 'success':
        return _err(message or tr('Check what you entered.'), 400)
    sp = A.scoped(SubscriptionPayment).order_by(SubscriptionPayment.id.desc()).first()       # the balance paid it all
    return jsonify({**_plan_payment(sp), 'message': message})


@bp.route('/api/m/billing/payments/<reference>')
def plan_payment(reference):
    _need_login()
    _business_wide()
    sp = A.scoped(SubscriptionPayment).filter_by(reference=reference).first_or_404()
    return jsonify(_plan_payment(A._refresh_subscription(sp.reference)))


# ---------------------------------------------------------------- withdrawing the balance
@bp.route('/api/m/withdraw')
def withdraw_options():
    _need_login('owner')
    tenant = A.current_tenant()
    form = A.WithdrawalForm()
    phone = A._normalize_tz_phone(tenant.phone or '')
    options = lambda field: [{'id': k, 'name': str(v)} for k, v in field.choices if k]
    waiting = A.scoped(Withdrawal).filter_by(status='verifying').order_by(Withdrawal.id.desc()).first()
    return jsonify(
        platform=tenant.payment_mode == 'platform', currency=tenant.currency or 'TZS', balance=_money(A.withdrawable(tenant.id)),
        phone=A.portal_ui.local_phone(phone) if phone else '', code_phone=_masked(phone) if phone and A.sms_is_configured() else None,
        methods=[{'id': m, 'name': str(n), 'least': A._min_withdrawal(m), 'fee': _money(A._withdraw_fee(m))}
                 for m, n in form.method.choices if m != 'lipa' or A.Config.CLICKPESA_PAYOUTS],
        banks=options(form.bank_name), lipa_networks=options(form.lipa_network),
        waiting=_withdrawal(waiting) if waiting and waiting.otp_expires_at and waiting.otp_expires_at > datetime.utcnow() else None)


def _masked(phone):
    return f'0{phone[3:6]} ••• {phone[-3:]}' if phone else ''


def _withdrawal(w):
    return {'id': w.id, 'status': w.status, 'amount': _money(w.amount), 'received': _money(w.sent_amount), 'fee': _money(w.fee_charged),
            'currency': w.tenant.currency or 'TZS', 'to': w.destination, 'sent_to': _masked(A._normalize_tz_phone(w.tenant.phone or '')),
            'can_resend': (w.otp_sends or 0) < 3, 'minutes': A.WITHDRAWAL_CODE_MINUTES}


@bp.route('/api/m/withdraw', methods=['POST'])
def withdraw_ask():
    _need_login('owner')
    if A.current_tenant().payment_mode != 'platform':
        return _err(tr('Your sales go straight to your own account, so there is nothing to withdraw here.'), 400)
    d = _body()
    level, message, resp = _web(A.request_withdrawal, _form({'method': 'mobile', **d}, (
        'amount', 'method', 'phone', 'lipa_namba', 'lipa_network', 'bank_name', 'bank_account', 'account_name', 'password')))
    wid = re.search(r'/earnings/withdraw/(\d+)/confirm', resp.headers.get('Location') or '')
    if wid:
        return jsonify(confirm=True, **_withdrawal(A.owned_or_404(Withdrawal, int(wid.group(1)))))
    if level != 'success':
        return _err(message or tr('Check what you entered.'), 400)
    return jsonify(confirm=False, message=message)


@bp.route('/api/m/withdraw/<int:wid>', methods=['POST'])
def withdraw_confirm(wid):
    """The code from the SMS (action: confirm), a new code (resend), or give up (cancel)."""
    _need_login('owner')
    w = A.owned_or_404(Withdrawal, wid)
    if w.status != 'verifying':
        return _err(tr('This withdrawal is already done or cancelled.'), 400)
    level, message, _ = _web(A.confirm_withdrawal, _form(_body(), ('action', 'code')), wid=wid)
    return _answer(level, message, withdrawal=_withdrawal(db.session.get(Withdrawal, wid)))


# ---------------------------------------------------------------- customer accounts (username and password)
def _plan_choices():
    return [{'id': p.id, 'name': p.name} for p in A.scoped(Plan).filter_by(is_active=True).order_by(Plan.name)]


def _account(u, full=False):
    now = datetime.utcnow()
    out = {'id': u.id, 'username': u.username, 'plan': u.plan.name if u.plan else None, 'active': bool(u.is_active),
           'state': 'disabled' if not u.is_active else 'expired' if u.expires_at and u.expires_at <= now else 'active',
           'expires': _iso(u.expires_at), 'notes': u.notes}
    if full:
        check = RadCheck.query.filter_by(username=u.username, attribute='Cleartext-Password').first()
        out.update(password=check.value if check else '', plan_id=u.plan_id, upload=u.upload_speed, download=u.download_speed,
                   cap_gb=u.data_cap // 1073741824 if u.data_cap else None, cap_period=u.data_cap_period or 'monthly', created=_iso(u.created_at))
    return out


@bp.route('/api/m/accounts')
def accounts():
    _need_login()
    _business_wide()
    q = A.scoped(RadUser)
    search = (request.args.get('search') or '').strip()[:64]
    if search:
        q = q.filter(or_(RadUser.username.like(f'%{search}%'), RadUser.notes.like(f'%{search}%')))
    page = q.order_by(RadUser.created_at.desc(), RadUser.id.desc()).paginate(page=_page(), per_page=PER_PAGE, error_out=False)
    return jsonify(items=[_account(u) for u in page.items], total=page.total, page=page.page, pages=page.pages,
                   plans=_plan_choices(), can_change=not current_user.is_viewer)


@bp.route('/api/m/accounts/<int:uid>')
def account(uid):
    _need_login()
    _no_viewer()
    u = A.owned_or_404(RadUser, uid)
    online = RadAcct.query.filter(RadAcct.username == u.username, RadAcct.acctstoptime.is_(None)).count()
    return jsonify(account=_account(u, True), plans=_plan_choices(), online=online, can_reset=current_user.has_role('admin'))


@bp.route('/api/m/accounts', methods=['POST'])
@bp.route('/api/m/accounts/<int:uid>', methods=['POST'])
def account_save(uid=None):
    _need_login()
    _no_viewer()
    d = _body()
    if uid:                                        # what the app didn't send stays as it is
        now = _account(A.owned_or_404(RadUser, uid), True)
        d = {**{k: now[k] for k in ('password', 'plan_id', 'notes', 'upload', 'download', 'cap_gb', 'cap_period', 'expires', 'active')}, **d,
             'username': now['username']}
    d['plan_id'] = d.get('plan_id') or 0
    ends = None
    if d.get('expires'):
        try:
            ends = datetime.fromisoformat(str(d['expires']).replace('Z', '+00:00'))
            ends = ends if ends.tzinfo is None else datetime.utcfromtimestamp(ends.timestamp())
        except (ValueError, OverflowError, OSError):
            return _err(tr('Check the dates.'), 400)
    form = _form({'username': str(d.get('username') or '').strip(), 'password': d.get('password'), 'plan_id': d['plan_id'], 'notes': d.get('notes'),
                  'is_active': d.get('active') is not False, 'upload_speed': d.get('upload'), 'download_speed': d.get('download'),
                  'data_cap': d.get('cap_gb') or None, 'data_cap_period': d.get('cap_period') or 'monthly',
                  'expires_at': ends.strftime('%Y-%m-%d %H:%M:%S') if ends else None})
    _as_form(form)
    check = A.UserForm()
    check.plan_id.choices = [(0, '-')] + [(p['id'], p['name']) for p in _plan_choices()]
    if uid and d['plan_id'] and d['plan_id'] not in dict(check.plan_id.choices):
        return _err(tr('Choose a speed plan that is in use.'), 400)
    problem = _problems(check)
    if problem:
        return problem
    level, message, _ = _web(A.edit_user, form, user_id=uid) if uid else _web(A.add_user, form)
    if level != 'success':
        return _err(message or tr('Check what you entered.'), 400)
    u = A.scoped(RadUser).filter_by(username=form['username']).first()
    return jsonify(ok=True, message=message, account=_account(u, True))


@bp.route('/api/m/accounts/<int:uid>/reset-cap', methods=['POST'])
def account_reset(uid):
    _need_login('admin')
    level, message, _ = _web(A.reset_user_data_cap, {}, user_id=uid)
    return _answer(level, message)


@bp.route('/api/m/accounts/<int:uid>', methods=['DELETE'])
def account_delete(uid):
    _need_login()
    _no_viewer()
    level, message, _ = _web(A.delete_user, {}, user_id=uid)
    return _answer(level, message)


# ---------------------------------------------------------------- sessions and the login log
@bp.route('/api/m/sessions')
def sessions():
    _need_login()
    tid = A.tenant_id()
    q = A._site_filters(tid, A.current_site())['sessions'](RadAcct.query)
    search = (request.args.get('search') or '').strip()[:64]
    if search:
        q = q.filter(or_(*[c.like(f'%{search}%') for c in (RadAcct.username, RadAcct.callingstationid, RadAcct.framedipaddress)]))
    status = request.args.get('status')
    if status == 'active':
        q = q.filter(RadAcct.acctstoptime.is_(None))
    elif status == 'closed':
        q = q.filter(RadAcct.acctstoptime.isnot(None))
    page = q.order_by(desc(RadAcct.acctstarttime)).paginate(page=_page(), per_page=PER_PAGE, error_out=False)
    rows = []
    for r in page.items:
        last = r.acctstoptime or r.acctupdatetime
        rows.append({'id': r.radacctid, 'user': r.username, 'online': r.acctstoptime is None, 'start': _iso(r.acctstarttime), 'stop': _iso(r.acctstoptime),
                     'seconds': max(int((last - r.acctstarttime).total_seconds()), 0) if last and r.acctstarttime else 0,
                     'down': int(r.acctoutputoctets or 0), 'up': int(r.acctinputoctets or 0), 'mac': r.callingstationid, 'ip': r.framedipaddress,
                     'where': A._session_where(r, tid), 'ended': r.acctterminatecause or None})
    return jsonify(items=rows, total=page.total, page=page.page, pages=page.pages)


@bp.route('/api/m/login-log')
def login_log():
    _need_login()
    _business_wide()
    mine = RadPostAuth.username.in_(A.tenant_usernames())
    q = RadPostAuth.query.filter(mine)
    search = (request.args.get('search') or '').strip()[:64]
    if search:
        q = q.filter(RadPostAuth.username.like(f'%{search}%'))
    want = {'ok': 'Access-Accept', 'refused': 'Access-Reject'}.get(request.args.get('status'))
    if want:
        q = q.filter(RadPostAuth.reply == want)
    page = q.order_by(desc(RadPostAuth.authdate), desc(RadPostAuth.id)).paginate(page=_page(), per_page=PER_PAGE, error_out=False)
    count = lambda reply: RadPostAuth.query.filter(mine, RadPostAuth.reply == reply).count()
    return jsonify(items=[{'id': r.id, 'user': r.username, 'ok': r.reply == 'Access-Accept', 'at': _iso(r.authdate)} for r in page.items],
                   total=page.total, page=page.page, pages=page.pages, accepted=count('Access-Accept'), refused=count('Access-Reject'))


# ---------------------------------------------------------------- making up for an outage
@bp.route('/api/m/outage', methods=['GET', 'POST'])
def outage():
    """POST without `apply`: who was hit and what it would cost. With it: give the time back."""
    _need_login('admin')
    d = _body()
    page = A._outage_work(_form(d), apply=request.method == 'POST' and d.get('apply') is True)
    if page.get('done'):
        return jsonify(ok=True, message=page['done'])
    if page['problem'] and d.get('apply') is True:
        return _err(page['problem'], 400)
    site, give = page['site'], page['give']
    return jsonify(
        problem=page['problem'], sites=[{'id': s.id, 'name': s.name, 'reyee': bool(s.ruijie_ready)} for s in page['sites']], site=site.id,
        reyee=page['reyee'], lengths=[{'id': m, 'name': A.format_minutes(m)} for m in (page['lengths'] if page['reyee'] else (60, 120, 180, 360, 720, 1440, 2880))],
        give=give or 0, checked=page['checked'],
        items=[{'id': v.id, 'code': v.code, 'phone': phone, 'started': _iso(v.first_used_at), 'ends': _iso(v.expires_at),
                'lost': A.format_minutes(lost), 'gets': A.format_minutes(give or lost)} for v, lost, phone in page['items']],
        sms={'ready': page['sms_ready'], 'on': page['send_sms'], 'text': page['template'], 'phones': page['with_phone'], 'parts': page['parts'],
             'price': page['price'], 'cost': _money(page['cost']), 'balance': _money(page['balance']) if page['balance'] is not None else None},
        sample=page['first'], currency=page['currency'],
        history=[{'id': o.id, 'site': o.site.name if o.site else None, 'from': _iso(o.starts_at), 'to': _iso(o.ends_at),
                  'guests': OutageCredit.query.filter_by(outage_id=o.id).count()} for o in page['history']])


# ---------------------------------------------------------------- the login page guests see, and the free trial
PORTAL_COLORS = ('#051D60', '#0F766E', '#15803D', '#B45309', '#B91C1C', '#7C3AED', '#DB2777', '#0F172A')


@bp.route('/api/m/portal')
def portal():
    _need_login('admin')
    t = A.current_tenant()
    hs = A._hotspot_settings(t)
    site = A.current_site() or A.tenant_sites(t.id)[0]
    trial = A._free_trial_stats(t.id)
    return jsonify(
        color=t.portal_color or A.portal_ui.DEFAULT_COLOR, colors=PORTAL_COLORS, style=t.portal_style or 'gradient', title=t.portal_title,
        message=t.portal_message, language=t.portal_language or 'en', show_voucher=bool(t.portal_show_voucher),
        show_packages=bool(t.portal_show_packages), layout=t.portal_package_layout or 'list',
        logo=f'{A.Config.PUBLIC_URL}/portal/logo/{t.slug}?v={int(t.portal_logo_at.timestamp())}' if t.portal_logo_at else None,
        wifi=hs['name'], support=hs['support'], currency=t.currency or 'TZS', payments=A.paylib.is_ready(A._tenant_account(t)), app=A._guest_app_link(t),
        packages=[{'name': p['name'], 'price': _money(p['price']), 'validity': A.format_minutes(p['validity_minutes'])} for p in A._guest_packages(t, site.id)[:6]],
        trial={'minutes': t.guest_trial_minutes or 0, 'plan_id': t.guest_trial_plan_id, 'who': t.guest_trial_who or 'new', 'every': t.guest_trial_every or 'once',
               'sites': [s.id for s in A.tenant_sites(t.id) if not s.guest_trial_off], 'used': trial['free_used'], 'bought': trial['free_bought'],
               'lengths': [{'id': m, 'name': A.format_minutes(m)} for m in A.GUEST_TRIAL_MINUTES]},
        sites=[{'id': s.id, 'name': s.name} for s in A.tenant_sites(t.id)], plans=_plan_choices())


@bp.route('/api/m/portal', methods=['POST'])
def portal_save():
    _need_login('admin')
    d, files = _body(), {}
    if d.get('logo'):
        try:
            data = base64.b64decode(str(d['logo'])[:A.MAX_LOGO_BYTES * 2], validate=True)
        except ValueError:
            data = b''
        files['logo'] = FileStorage(io.BytesIO(data), filename='logo', name='logo')
    form = _form({'color': d.get('color'), 'style': d.get('style'), 'title': d.get('title'), 'message': d.get('message'), 'language': d.get('language'),
                  'package_layout': d.get('layout'), 'show_voucher': bool(d.get('show_voucher')), 'show_packages': bool(d.get('show_packages')),
                  'remove_logo': bool(d.get('remove_logo'))})
    _as_form(form, files)
    problem = _problems(A.PortalSettingsForm())
    if problem:
        return problem
    level, message, _ = _web(A.portal_settings, form, files)
    return _err(message, 400) if level != 'success' else portal()


@bp.route('/api/m/portal/trial', methods=['POST'])
def portal_trial():
    _need_login('admin')
    level, message, _ = _web(A.guest_trial_settings, _form(_body(), ('minutes', 'plan_id', 'who', 'every', 'sites')))
    return _answer(level, message)


# ---------------------------------------------------------------- payments and SMS to guests
@bp.route('/api/m/settings/payments')
def payment_settings():
    _need_login('owner')
    t = A.current_tenant()
    platform = A._platform_account()
    count, amount = A.sms_totals(t.id, A._month_start())
    return jsonify(
        mode=t.payment_mode, provider=t.own_provider or 'snippe', client_id=t.clickpesa_client_id,
        # whether a key is saved, never the key itself
        saved={'snippe_api_key': bool(t.snippe_api_key_enc), 'snippe_webhook_key': bool(t.snippe_webhook_key_enc),
               'api_key': bool(t.clickpesa_api_key_enc), 'checksum_key': bool(t.clickpesa_checksum_key_enc)},
        webhooks={'snippe': A._link('snippe_webhook'), 'clickpesa': A._link('clickpesa_webhook')},
        platform_ready=A.paylib.is_ready(platform), fee_percent=float(A._fee_percent(t)), currency=t.currency or 'TZS',
        sms={'on': bool(t.sms_to_guests), 'ready': A.sms_is_configured(), 'price': A.Config.SMS_PRICE, 'month': count, 'month_cost': _money(amount)})


@bp.route('/api/m/settings/payments', methods=['POST'])
def payment_settings_save():
    _need_login('owner')
    t, d = A.current_tenant(), _body()
    form = _form({'payment_mode': d.get('mode') or t.payment_mode, 'own_provider': d.get('provider') or t.own_provider or 'snippe',
                  'client_id': d['client_id'] if 'client_id' in d else t.clickpesa_client_id, 'clear_checksum': d.get('clear_checksum') is True,
                  **{k: d.get(k) for k in ('snippe_api_key', 'snippe_webhook_key', 'api_key', 'checksum_key')}})
    _as_form(form)
    problem = _problems(A.PaymentSettingsForm())
    if problem:
        return problem
    level, message, _ = _web(A.payment_settings, form)
    return _answer(level, message)


@bp.route('/api/m/settings/payments/test', methods=['POST'])
def payment_settings_test():
    _need_login('owner')
    level, message, _ = _web(A.test_payment_settings, {})
    return _err(message, 400) if level != 'success' else _answer(level, message)


@bp.route('/api/m/settings/sms', methods=['POST'])
def guest_sms():
    _need_login('owner')
    level, message, _ = _web(A.sms_setting, {'sms': 'on' if _body().get('on') is True else 'off'})
    return _answer(level, message)


# ---------------------------------------------------------------- equipment
def _f(name, label, type='text', value=None, hint=None, help=None, options=None, optional=False):
    """One field of a form the app draws."""
    return {'name': name, 'label': label, 'type': type, 'value': value, 'hint': hint, 'help': help, 'options': options, 'optional': optional}


def _do(action, button, title=None, about=None, fields=(), style='primary', ask=None):
    return {'action': action, 'button': button, 'title': title, 'about': about, 'fields': list(fields), 'style': style, 'ask': ask}


def _copy(*pairs):
    return [{'label': a, 'value': str(b)} for a, b in pairs if b]


def _keep(saved):
    return tr('Saved: leave empty to keep') if saved else None


def _omada(site, full):
    on, error = bool(site.omada_ready), site.omada_error
    out = {'on': on, 'error': error, 'status': tr("SafeNet's Omada Controller") if site.omada_hosted else tr('Your Omada Controller') if on else None}
    if not full:
        return out
    out['about'] = tr("For Omada access points (EAP225 and others). Guests get SafeNet's login page with your packages and mobile money; SafeNet then lets them online through the Omada Controller. No gateway box needed.")
    v, forms, lists = A._docs_values(), [], []
    ready = A._omada_openapi_available()
    if ready and (site.omada_hosted or not on):
        forms.append(_do('wifi', tr('Save') if site.omada_ssid else tr('Create my Wi-Fi'), tr('Your Wi-Fi name'),
                         tr('An open Wi-Fi with your SafeNet login page: guests buy a package or enter a voucher to get online.'),
                         [_f('wifi_name', tr('Name guests will see'), value=site.omada_ssid, hint=tr('e.g. Zulu Connect WiFi'))]))
        if site.omada_ssid:
            out['steps'] = [tr('Plug the access point into your internet router and wait 2 minutes. If it was used before, hold its Reset button for 10 seconds.'),
                            tr('Open its page from a phone on the same router, log in with admin / admin, choose AP Mode and skip any TP-Link sign-in.'),
                            tr('In Controller Settings, turn on Cloud-Based Controller Management and enter the address below. Save.')]
            out['copy'] = _copy((tr('Controller address'), v['omada_host']))
            forms.append(_do('adopt', tr('Add'), tr('Add it to SafeNet'), tr('Its MAC address is on the label on the back.'), [
                _f('mac', tr('MAC address'), hint='B8-FB-B3-79-C7-E6'), _f('username', tr('Its username'), hint=tr('if you set one'), optional=True),
                _f('password', tr('Its password'), 'password', optional=True)]))
            devices, guests, problem = A._omada_site_now(site)
            out['error'] = error or (tr('SafeNet could not read your access points right now: {error}', error=problem) if problem else None)
            lists.append({'title': tr('Your access points'), 'empty': tr('No access points yet. Follow steps 1–3 above.'), 'items': [
                {'title': d.get('name') or d.get('mac'), 'sub': ' · '.join(x for x in (d.get('model') or d.get('modelName'), d.get('mac'), d.get('ip')) if x),
                 'tag': d['label'], 'color': d['color']} for d in devices]})
            lists.append({'title': tr('Guests on the Wi-Fi now'), 'empty': tr('No phones on the Wi-Fi right now.'), 'items': [
                {'title': x['name'], 'sub': ' · '.join(y for y in (x['mac'], x['code'], tr('{time} left', time=x['left']) if x['left'] else '', x['why'] if x['authorized'] and not x['username'] else '') if y),
                 'tag': x['state'], 'color': x['color']} for x in guests]})
    elif site.omada_hosted:
        out['steps'] = [tr("Plug each EAP into the site's internet router (it needs internet, nothing else)."),
                        tr("On the EAP's own page, set the controller address to the one below."),
                        tr("Tell SafeNet support the EAP's MAC address (on its label). We adopt it into your site and switch on your login page.")]
        out['copy'] = _copy((tr('Controller address'), v['omada_host']))
    elif A._omada_hosted_available():
        forms.append(_do('hosted', tr("Use SafeNet's controller"), tr("Use SafeNet's controller (recommended)"),
                         tr('Nothing to install at the site: your access points connect to SafeNet over the internet.')))
    if not site.omada_hosted:
        forms.append(_do('own', tr('Save and test'), tr('Or use your own Omada Controller') if forms else tr('Your Omada Controller'), None, [
            _f('omada_url', tr('Controller address'), 'url', site.omada_url, 'https://203.0.113.5:8043'), _f('omada_user', tr('Hotspot operator'), value=site.omada_user),
            _f('omada_password', tr('Operator password'), 'password', hint=_keep(site.omada_password_enc), optional=bool(site.omada_password_enc)),
            _f('omada_verify_tls', tr('Controller has a trusted certificate'), 'switch', bool(site.omada_verify_tls))], style='secondary'))
        if site.omada_url and site.portal_token:
            out['steps'] = [tr('In your Omada Controller: Settings, Authentication, Portal, Create New Portal. Choose your guest Wi-Fi and External Portal Server.'),
                            tr('Enter the portal address below, and allow SafeNet in Pre-Authentication Access.'),
                            tr('Under Hotspot Manager, Operators, create the hotspot operator you entered above.'),
                            tr('The controller must be reachable from the internet.')]
            out['copy'] = _copy((tr('Custom portal server URL:'), f"{v['public_url']}/omada/{site.portal_token}"), (tr('Allow before login (walled garden)'), v['public_host']))
    if on:
        forms.append(_do('remove', tr('Remove'), style='danger', ask=tr('Stop using Omada at {site}?', site=site.name)))
    return {**out, 'forms': forms, 'lists': lists}


def _unifi(site, full):
    out = {'on': bool(site.unifi_ready), 'error': site.unifi_error, 'status': site.unifi_ssid or (tr('Your UniFi controller') if site.unifi_ready else None)}
    if not full:
        return out
    out['about'] = tr('For Ubiquiti UniFi access points (U6, U7, UAP-AC…). Guests get SafeNet\'s login page, and SafeNet lets them online through the UniFi controller.')
    v, forms = A._docs_values(), []
    ip = v['unifi_portal_ip'] or v['server_ip']
    if site.unifi_ready and site.unifi_hosted:
        out['steps'] = [tr('Plug each access point into your internet router (with its PoE adapter).'),
                        tr("Point it at SafeNet: open the access point's address with SSH (user and password ubnt for a new one) and type the line below."),
                        tr('Add it here with the MAC address from its label.')]
        out['copy'] = _copy((tr('Type this on the access point'), f"set-inform {v['unifi_inform_url']}"))
        forms.append(_do('adopt', tr('Add access points'), tr('Add access points'), tr('Several access points: one per line.'),
                         [_f('macs', tr('MAC address'), 'lines', hint='F4:92:BF:12:34:56')]))
        macs = [m for m in (site.unifi_aps or '').split(',') if m]
        out['lists'] = [{'title': tr('Your access points'), 'empty': tr('None yet.'), 'items': [{'title': m.upper()} for m in macs]}]
    elif site.unifi_ready:
        out['steps'] = [tr('Make the guest Wi-Fi open (no password) and turn on the hotspot / guest portal for it.'),
                        tr('Authentication: External portal server, with the address below.'), tr('Allow the addresses below before login.')]
        out['copy'] = _copy((tr('External portal server'), ip), (tr('Allow before login (walled garden)'), f"{ip}/32 {v['unifi_portal_host']}"))
    else:
        if A._unifi_hosted_available():
            forms.append(_do('hosted', tr("Use SafeNet's controller"), tr("Recommended: use SafeNet's UniFi controller"),
                             tr('Nothing else to buy or run. SafeNet makes the site, the guest Wi-Fi and the login page; you point the access points at SafeNet and add them by MAC address.'),
                             [_f('wifi_name', tr('Wi-Fi name guests will see'), hint=tr('e.g. Zulu Free WiFi'), optional=True)]))
        forms.append(_do('own', tr('Connect'), tr('Or use your own UniFi controller') if forms else tr('Your UniFi controller'), None, [
            _f('unifi_url', tr('Controller address (reachable from the internet)'), 'url', site.unifi_url, 'https://203.0.113.5:8443'),
            _f('unifi_site', tr('Site short name (from the address bar, often default)'), value=site.unifi_site or 'default'),
            _f('unifi_user', tr('Username (a local admin, not a UI.com account)'), value=site.unifi_user),
            _f('unifi_password', tr('Password'), 'password', hint=_keep(site.unifi_password_enc), optional=bool(site.unifi_password_enc)),
            _f('unifi_verify_tls', tr('Controller has a trusted certificate'), 'switch', bool(site.unifi_verify_tls))], style='secondary'))
    if site.unifi_ready:
        forms.append(_do('remove', tr('Remove'), style='danger', ask=tr('Stop using UniFi at {site}?', site=site.name)))
    return {**out, 'forms': forms}


def _wifidog(site, full):
    out = {'on': bool(site.wifidog_enabled), 'error': None, 'status': tr('Switched on') if site.wifidog_enabled else None, 'seen': _iso(site.wifidog_seen_at)}
    if not full:
        return out
    out['about'] = tr('For Ruijie RG-AP access points, OpenWrt and Cudy routers, Comfast, Wavlink and any other device with WiFiDog web authentication.')
    if not site.wifidog_enabled:
        return {**out, 'forms': [_do('enable', tr('Switch on WiFiDog'))]}
    v, path = A._docs_values(), f'/wifidog/{site.portal_token}/'
    out['steps'] = [tr('Enter these on the device'), tr('Gateway ID: any name, different on each device. Wi-Fi security: open (no password), web authentication on.')]
    out['copy'] = _copy((tr('Authentication server URL'), v['wifidog_base'] + path), (tr('Server address'), v['wifidog_host']), (tr('Port'), v['wifidog_port']),
                        (tr('Path'), path), (tr('Portal server IP'), v['server_ip']))
    sip = v['server_ip'] or 'SAFENET_IP'
    out['code'] = [{'title': 'Ruijie RG-AP', 'text': f"config\nweb-auth template safenet\n ip {sip}\n url {v['wifidog_base']}{path}\n exit\nwlansec 1\n web-auth portal safenet\n webauth\n end\nwrite"},
                   {'title': 'OpenWrt · Cudy (/etc/wifidog.conf)', 'text': f"GatewayID {re.sub(r'[^a-z0-9-]+', '-', site.name.lower())}\nGatewayInterface br-lan\nAuthServer {{\n    Hostname {v['wifidog_host']}\n    SSLAvailable no\n    HTTPPort {v['wifidog_port']}\n    Path {path}\n}}\nCheckInterval 60\nClientTimeout 5"}]
    return {**out, 'forms': [_do('disable', tr('Switch off'), style='danger', ask=tr('Switch this off? Guests can no longer log in through these devices.'))]}


def _hotspot(site, full):
    problem = site.hotspot_problem or ''
    error = None
    if site.hotspot_enabled and problem == 'shared':
        error = tr("This site's internet address is shared with another SafeNet business, so SafeNet can't tell their access points apart. Ask the internet provider for your own (public) IP, or use a SafeNet gateway or MikroTik.")
    elif site.hotspot_enabled and problem.startswith('nas:'):
        error = tr("This internet address is already a RADIUS client ({name}). Use that client's secret on the access points, or remove it under RADIUS clients.", name=problem[4:])
    out = {'on': bool(site.hotspot_enabled), 'error': error,
           'status': (A.HOTSPOT_KINDS.get(site.hotspot_kind) or tr('Switched on')) if site.hotspot_enabled else None, 'seen': _iso(site.hotspot_seen_at)}
    if not full:
        return out
    out['about'] = tr('For Grandstream GWN, Cambium, CoovaChilli (OpenWrt) and other access points with an external login page and RADIUS.')
    if not site.hotspot_enabled:
        return {**out, 'forms': [_do('enable', tr('Switch on RADIUS access points'))]}
    v = A._docs_values()
    out['steps'] = [tr('Enter these on the access point or its controller'), tr('Turn accounting on, interim update 60 seconds. Leave the guest Wi-Fi open (no password).')]
    out['copy'] = _copy((tr('External login page (splash page) URL'), f"{v['public_url']}/hs/{site.portal_token}"), (tr('RADIUS server'), v['server_ip'] or v['public_host']),
                        (tr('Ports'), '1812 / 1813'), (tr('RADIUS secret'), A.current_tenant().radius_secret),
                        (tr('Allow before login (walled garden)'), ' '.join(x for x in (v['public_host'], v['server_ip']) if x)),
                        (tr('Internet address SafeNet sees'), site.hotspot_ip), (tr('Send this to support'), site.hotspot_unknown))
    return {**out, 'forms': [_do('new-secret', tr('Make a new secret'), style='secondary', ask=tr('Make a new secret? Every access point of this business must then get the new one.')),
                             _do('disable', tr('Switch off'), style='danger', ask=tr('Switch this off? Guests can no longer log in through these devices.'))]}


def _reyee(site, full):
    out = {'on': bool(site.ruijie_ready), 'error': site.ruijie_error,
           'status': (site.ruijie_group_name or tr('Connected')) if site.ruijie_ready else tr('Waiting for SafeNet') if site.ruijie_managed else None,
           'waiting': bool(site.ruijie_managed and not site.ruijie_group_id)}
    if not full:
        return out
    out['about'] = tr("For Reyee access points (RG-RAP…). Guests buy on SafeNet, and SafeNet creates the same code on Ruijie Cloud, so it works on Ruijie's login page.")
    managed, by_safenet, forms, copy, steps = site.ruijie_managed, A._platform_ruijie() is not None, [], [], []
    rj = A._ruijie_status(site) if site.ruijie_cloud_url else None
    if managed:
        copy = _copy((tr('Serial number (SN) from the label'), site.ruijie_sn), (tr('Wi-Fi name'), site.ruijie_ssid))
        if not site.ruijie_group_id:
            steps = [tr('Waiting for SafeNet to add them. Keep the access point plugged in and connected to the internet. You will get an email when it is ready.')]
            forms.append(_do('check', tr('Check now'), style='secondary'))
        else:
            steps = [tr('Connected. Guests see your login page, pay and are connected by themselves; packages and prices come from SafeNet.')]
    else:
        if by_safenet and not site.ruijie_appid:
            forms.append(_do('managed', tr('Send'), tr('Recommended: let SafeNet set it up'),
                             tr('Plug the access point into your internet router and give us its serial number. SafeNet adds it, makes the Wi-Fi and the login page. No Ruijie account or keys needed.'),
                             [_f('sn', tr('Serial number (SN) from the label'), 'lines', hint='G1UB16E017692', help=tr('Several access points: one per line.')),
                              _f('ssid', tr('Wi-Fi name (optional)'), hint=f'{site.name} WiFi', optional=True)]))
        if rj and site.ruijie_group_id:
            v = A._docs_values()
            copy = _copy((tr('Link for the Ruijie login page'), rj['buy_url']), (tr('Allowed domain (walled garden)'), v['public_host']))
            steps = [tr("In Ruijie Cloud: Captive Portal, Add Portal Page, Auth Mode Custom HTML, then upload SafeNet's login page (the file below).")]
            out['file'] = {'label': tr('Download login page (.zip)'), 'path': f'/api/m/sites/{site.id}/reyee-portal.zip', 'name': 'safenet-ruijie.zip', 'mime': 'application/zip'}
            forms.append(_do('read', tr('Read packages'), style='secondary'))
        if rj and rj['projects'] and (len(rj['projects']) > 1 or not site.ruijie_group_id):
            forms.append(_do('project', tr('Use this project'), tr('Ruijie Cloud project with these access points'), None,
                             [_f('group_id', tr('Project'), 'select', site.ruijie_group_id, options=[{'id': str(a), 'name': b} for a, b in rj['projects']])], style='secondary'))
        forms.append(_do('save', tr('Connect'), tr('Or use your own Ruijie Cloud account') if by_safenet and not site.ruijie_appid else tr('Your Ruijie Cloud account'), None, [
            _f('cloud', tr('Ruijie Cloud server'), 'select', site.ruijie_cloud_url, options=[{'id': a, 'name': b} for a, b in A.ruijie.CLOUDS.items()]),
            _f('appid', tr('App ID'), value=site.ruijie_appid), _f('secret', tr('App secret'), 'password', hint=_keep(site.ruijie_secret_enc), optional=bool(site.ruijie_secret_enc))],
            style='secondary'))
    if rj and site.ruijie_group_id:
        out['lists'] = [{'title': tr('Ruijie packages:').rstrip(':'), 'empty': tr('none yet'), 'items': [{'title': p['name'], 'tag': p['label']} for p in rj['packages']]}]
        steps.append(tr('{ok} codes made on Ruijie Cloud, {waiting} waiting, {failed} failed', ok=rj['ok'], waiting=rj['waiting'], failed=rj['failed']))
        if rj['failed']:
            forms.append(_do('retry', tr('Try failed codes again'), style='secondary'))
        if rj['unmatched'] and not managed:
            out['error'] = out['error'] or ' '.join([tr("These SafeNet packages have no Ruijie package with the same duration, so their codes would not work on Ruijie's page:"),
                                                     ', '.join(p.name for p in rj['unmatched']) + '.', tr('Create matching packages in Ruijie Cloud, then press Read packages.')])
    if rj:
        forms.append(_do('remove', tr('Remove Ruijie Cloud'), style='danger', ask=tr('Stop making codes on Ruijie Cloud for this site?')))
    return {**out, 'steps': steps, 'copy': copy, 'forms': forms, 'manage': bool(site.ruijie_ready)}


KINDS = {'omada': ('TP-Link Omada', 'EAP225, EAP610, EAP650…', _omada, 'omada'), 'reyee': ('Reyee', 'RG-RAP, RG-EG…', _reyee, 'reyee'),
         'unifi': ('UniFi', 'U6, U7, UAP-AC…', _unifi, 'unifi'), 'wifidog': ('Ruijie RG-AP, OpenWrt, Cudy', 'WiFiDog', _wifidog, 'wifidog'),
         'hotspot': ('Grandstream, Cambium', 'RADIUS', _hotspot, 'radius-aps')}


def _kind(kind):
    return KINDS.get(kind) or abort(404)


@bp.route('/api/m/equipment')
def equipment():
    """Every site with what is connected there, and the business's routers, gateway boxes and RADIUS clients."""
    _need_login('admin')
    now = datetime.utcnow()
    state = lambda x, seen: A._device_state(seen, now) if x.is_active else 'off'
    sites = A.tenant_sites()
    vpn = {r.nas_id for r in A.scoped(Router)}
    return jsonify(
        sites=[{'id': s.id, 'name': s.name, 'location': s.location, 'wifi': s.join_ssid or '', 'wifi_name': s.wifi_ssid, 'wifi_password': s.wifi_password,
                'kinds': [{'id': k, 'name': n, 'models': m, **fn(s, False)} for k, (n, m, fn, _) in KINDS.items()]} for s in sites],
        routers=[{'id': r.id, 'name': r.name, 'mikrotik': r.vendor == 'mikrotik', 'ip': r.tunnel_ip, 'site': _site_name(r.site_id), 'on': bool(r.is_active),
                  'last': _iso(r.last_handshake_at), 'state': state(r, r.last_handshake_at)} for r in A.scoped(Router).order_by(Router.name)],
        gateways=[{'id': x.id, 'name': x.name, 'key': x.key_prefix, 'site': _site_name(x.site_id), 'on': bool(x.is_active), 'last': _iso(x.last_seen_at),
                   'state': state(x, x.last_seen_at)} for x in A.scoped(Gateway).order_by(Gateway.name)],
        clients=[{'id': n.id, 'name': n.shortname, 'ip': n.nasname, 'site': _site_name(n.site_id), 'on': bool(n.is_active), 'vendor': n.vendor,
                  'about': n.description} for n in A.scoped(Nas).order_by(Nas.shortname) if n.id not in vpn and n.vendor != 'hotspot'],
        vendors=[{'id': k, 'name': str(v)} for k, v in A.Config.SUPPORTED_VENDORS])


@bp.route('/api/m/sites/<int:sid>/equipment/<kind>')
def equipment_kind(sid, kind):
    _need_login('admin')
    site = A.owned_or_404(Site, sid)
    name, models, fn, guide = _kind(kind)
    return jsonify(id=kind, name=name, models=models, guide=guide, site={'id': site.id, 'name': site.name}, **fn(site, True))


@bp.route('/api/m/sites/<int:sid>/equipment/<kind>', methods=['POST'])
def equipment_do(sid, kind):
    _need_login('admin')
    _kind(kind)
    site, d = A.owned_or_404(Site, sid), _body()
    action = str(d.get('action') or '')
    view = {'omada': A.site_omada, 'unifi': A.site_unifi, 'wifidog': A.site_wifidog, 'hotspot': A.site_hotspot, 'reyee': A.site_ruijie_cloud}[kind]
    if kind == 'omada' and action in ('wifi', 'adopt'):
        view = A.site_wifi_setup if action == 'wifi' else A.site_wifi_adopt
    if kind in ('wifidog', 'hotspot') and action not in ('enable', 'disable', 'new-secret'):
        abort(400)
    level, message, _ = _web(view, _form(d), site_id=site.id)
    return _answer(level, message)


@bp.route('/api/m/sites/<int:sid>/reyee-portal.zip')
def reyee_portal_zip(sid):
    _need_login('admin')
    return A.site_ruijie_portal(site_id=A.owned_or_404(Site, sid).id)


@bp.route('/api/m/sites/<int:sid>/details', methods=['POST'])
def site_details(sid):
    """A site's name, place and guest Wi-Fi (name and password, for the QR code)."""
    _need_login('admin')
    site, d = A.owned_or_404(Site, sid), _body()
    now = {'name': site.name, 'location': site.location, 'wifi_ssid': site.wifi_ssid, 'wifi_password': site.wifi_password}
    form = {k: str((d[k] if k in d else now[k]) or '') for k in now}
    if not form['name'].strip():
        return _err(tr('Give the site a name.'), 400)
    level, message, _ = _web(A.edit_site, form, site_id=site.id)
    return _answer(level, message)


@bp.route('/api/m/sites/<int:sid>', methods=['DELETE'])
def site_delete(sid):
    _need_login('admin')
    level, message, _ = _web(A.delete_site, {}, site_id=A.owned_or_404(Site, sid).id)
    return _err(message, 400) if level != 'success' else _answer(level, message)


# --- routers on the VPN
def _plain(markup):
    return html.unescape(str(markup)).strip()


@bp.route('/api/m/routers', methods=['POST'])
def router_add():
    _need_login('admin')
    level, message, resp = _web(A.add_router, _form(_body(), ('name', 'vendor', 'site_id')))
    rid = re.search(r'/routers/(\d+)/script', resp.headers.get('Location') or '')
    return jsonify(ok=True, id=int(rid.group(1)), message=message) if rid else _err(message or tr('Check what you entered.'), 400)


@bp.route('/api/m/routers/<int:rid>/setup')
def router_setup(rid):
    """What to paste into the router: the whole script, and just the lines for stats and control."""
    _need_login('admin')
    router = A.owned_or_404(Router, rid)
    v = A._router_setup(router)
    hub, mikrotik = v['hub'], router.vendor == 'mikrotik'
    out = {'id': router.id, 'name': router.name, 'mikrotik': mikrotik, 'ip': router.tunnel_ip, 'online': bool(v['online']), 'on': bool(router.is_active), 'ready': hub is not None}
    if hub is None:
        return jsonify(**out, problem=tr("The SafeNet VPN hub isn't running yet, so this script can't be generated. Please try again later."))
    cfg = A.Config
    if mikrotik:
        out['script'] = _plain(render_template('routers/_script.html', **v))
        out['control'] = _plain(get_template_attribute('routers/_access.html', 'access_lines')(v['api_password'], cfg.WG_SERVER_IP))
    else:
        out['copy'] = _copy((tr('Interface private key'), v['private_key']), (tr('Interface address'), f'{router.tunnel_ip}/16'), (tr('Peer public key'), hub.public_key),
                            (tr('Peer endpoint'), f'{cfg.WG_ENDPOINT}:{hub.listen_port}'), (tr('Peer allowed IPs'), f'{cfg.WG_SERVER_IP}/32'),
                            (tr('RADIUS server'), cfg.WG_SERVER_IP), (tr('Ports'), '1812 / 1813'), (tr('RADIUS secret'), router.nas.secret if router.nas else ''))
    return jsonify(**out)


@bp.route('/api/m/routers/<int:rid>/toggle', methods=['POST'])
def router_toggle(rid):
    _need_login('admin')
    level, message, _ = _web(A.toggle_router, {}, router_id=rid)
    return _answer(level, message)


@bp.route('/api/m/routers/<int:rid>', methods=['DELETE'])
def router_delete(rid):
    _need_login('admin')
    level, message, _ = _web(A.delete_router, {}, router_id=rid)
    return _answer(level, message)


# --- gateway boxes
@bp.route('/api/m/gateways', methods=['POST'])
def gateway_add():
    _need_login('admin')
    d = _body()
    name = str(d.get('name') or '').strip()[:64]
    if not name:
        return _err(tr('Give the gateway a name.'), 400)
    if A._plan_limit_reached(A.current_tenant(), 'gateways'):
        return _err(tr('Your plan does not allow more gateways. Upgrade on the Billing page.'), 400)
    _as_form(_form(d, ('site_id',)))
    gw, key = A._new_gateway(name, A._site_from_form())
    return jsonify(ok=True, id=gw.id, name=gw.name, file='/etc/safenet-gateway/gateway.env', restart='sudo systemctl restart safenet-gw-portal',
                   text=f'SAFENET_API_URL="{A._docs_values()["public_url"]}"\nSAFENET_API_KEY="{key}"')


@bp.route('/api/m/gateways/<int:gid>', methods=['DELETE'])
def gateway_delete(gid):
    _need_login('admin')
    level, message, _ = _web(A.delete_gateway, {}, gateway_id=gid)
    return _answer(level, message)


@bp.route('/api/m/gateways/<int:gid>/revoke', methods=['POST'])
def gateway_revoke(gid):
    _need_login('admin')
    level, message, _ = _web(A.revoke_gateway, {}, gateway_id=gid)
    return _answer(level, message)


# --- RADIUS clients (other routers with a fixed address)
def _own_client(nid):
    n = A.owned_or_404(Nas, nid)
    if n.vendor == 'hotspot' or A.scoped(Router).filter_by(nas_id=n.id).first():
        abort(404)                                 # made by SafeNet: changed with its router or access points
    return n


@bp.route('/api/m/radius-clients/<int:nid>')
def client(nid):
    _need_login('admin')
    n = _own_client(nid)
    return jsonify(id=n.id, ip=n.nasname, name=n.shortname, secret=n.secret, vendor=n.vendor, about=n.description, on=bool(n.is_active),
                   server=A._docs_values()['server_ip'])


@bp.route('/api/m/radius-clients', methods=['POST'])
@bp.route('/api/m/radius-clients/<int:nid>', methods=['POST'])
def client_save(nid=None):
    _need_login('admin')
    d, n = _body(), _own_client(nid) if nid else None
    have = lambda k, v=None: d[k] if k in d else getattr(n, {'ip': 'nasname', 'name': 'shortname', 'about': 'description'}.get(k, k), v) if n else v
    form = _form({'nasname': str(have('ip') or '').strip(), 'shortname': str(have('name') or '').strip(), 'secret': have('secret'), 'vendor': have('vendor', 'standard'),
                  'type': (n.type if n else None) or 'other', 'description': have('about'), 'is_active': (d['on'] if 'on' in d else n.is_active if n else True) is not False,
                  'ports': n.ports if n else None, 'server': n.server if n else None, 'community': n.community if n else None})
    _as_form(form)
    check = A.NasForm()
    check.vendor.choices = A.Config.SUPPORTED_VENDORS
    problem = _problems(check)
    if problem:
        return problem
    level, message, _ = _web(A.edit_nas, form, nas_id=nid) if nid else _web(A.add_nas, form)
    return _answer(level, message) if level == 'success' else _err(message or tr('Check what you entered.'), 400)


@bp.route('/api/m/radius-clients/<int:nid>', methods=['DELETE'])
def client_delete(nid):
    _need_login('admin')
    level, message, _ = _web(A.delete_nas, {}, nas_id=_own_client(nid).id)
    return _answer(level, message)


# ---------------------------------------------------------------- guides and the privacy policy, as blocks the app draws
class _Tree(HTMLParser):
    VOID = {'br', 'img', 'hr', 'meta', 'link', 'input'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = {'tag': 'root', 'a': {}, 'c': []}
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = {'tag': tag, 'a': dict(attrs), 'c': []}
        self.stack[-1]['c'].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]['tag'] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1]['c'].append(data)


def _cls(n):
    return (n['a'].get('class') or '').split()


def _text(n):
    return n if isinstance(n, str) else ''.join(_text(c) for c in n['c'])


_BLOCKS = {'p', 'ul', 'ol', 'pre', 'div', 'table', 'h1', 'h2', 'h3', 'section'}


def _spans(nodes, style=None):
    """Words with their style: [{'x': text, 'b': bold, 'i': italic, 'c': code, 'guide'/'url': link}]."""
    out = []
    for n in nodes:
        if isinstance(n, str):
            t = re.sub(r'\s+', ' ', n)
            if t:
                out.append({'x': t, **(style or {})})
        elif n['tag'] == 'br':
            out.append({'x': '\n'})
        elif n['tag'] != 'i' or not any(c.startswith('bi') for c in _cls(n)):
            more = {'strong': {'b': 1}, 'b': {'b': 1}, 'em': {'i': 1}, 'code': {'c': 1}}.get(n['tag'], {})
            if n['tag'] == 'a':
                href = n['a'].get('href') or ''
                guide = re.search(r'/docs/([\w-]+)', href)
                more = {'guide': guide.group(1)} if guide else {'url': href} if re.match(r'(https?|mailto|tel):', href) else {}
            out += _spans(n['c'], {**(style or {}), **more})
    return out


def _trim(spans):
    out = [dict(s) for s in spans]
    if out:
        out[0]['x'] = out[0]['x'].lstrip()
        out[-1]['x'] = out[-1]['x'].rstrip()
    return [s for s in out if s['x']]


def _blocks(nodes):
    out, line = [], []

    def flush():
        spans = _trim(_spans(line))
        if spans:
            out.append({'t': 'p', 's': spans})
        line.clear()
    for n in nodes:
        if isinstance(n, str) or n['tag'] not in _BLOCKS:
            line.append(n)
            continue
        flush()
        tag, cls = n['tag'], _cls(n)
        if tag in ('h1', 'h2', 'h3'):
            out.append({'t': 'h', 'n': int(tag[1]), 's': _trim(_spans(n['c']))})
        elif tag == 'p':
            spans = _trim(_spans(n['c']))
            if spans:
                out.append({'t': 'p', 's': spans})
        elif tag == 'pre':
            out.append({'t': 'code', 'x': _text(n).strip('\n')})
        elif tag in ('ul', 'ol'):
            items = []
            for li in n['c']:
                if isinstance(li, str) or li['tag'] != 'li':
                    continue
                kids, title = list(li['c']), None
                while kids and isinstance(kids[0], str) and not kids[0].strip():
                    kids.pop(0)
                if 'steps' in cls and kids and not isinstance(kids[0], str) and kids[0]['tag'] == 'strong':
                    title = _text(kids.pop(0)).strip()
                items.append({'title': title, 'b': _blocks(kids)})
            out.append({'t': 'steps' if 'steps' in cls else tag, 'items': items})
        elif tag == 'table':
            rows = [[c for c in tr_['c'] if not isinstance(c, str) and c['tag'] in ('td', 'th')] for tr_ in _find(n, 'tr')]
            head = rows.pop(0) if rows and all(c['tag'] == 'th' for c in rows[0]) and len(rows[0]) > 1 else None
            out.append({'t': 'table', 'head': [_text(c).strip() for c in head] if head else None, 'rows': [[_trim(_spans(c['c'])) for c in r] for r in rows]})
        elif 'flow' in cls:
            boxes = [b for b in n['c'] if not isinstance(b, str)]
            out.append({'t': 'flow', 'items': [{'arrow': _text(b).strip()} if 'arr' in _cls(b) else
                                               {'x': ''.join(_text(c) for c in b['c'] if isinstance(c, str) or c['tag'] != 'small').strip(),
                                                'sub': ' '.join(_text(c) for c in b['c'] if not isinstance(c, str) and c['tag'] == 'small') or None, 'on': 'hl' in _cls(b)}
                                               for b in boxes]})
        elif 'cards' in cls:
            cards = []
            for a in n['c']:
                if isinstance(a, str) or a['tag'] != 'a':
                    continue
                part = lambda test: next((_text(c).strip() for c in a['c'] if not isinstance(c, str) and test(c)), None)
                cards.append({'guide': (re.search(r'/docs/([\w-]+)', a['a'].get('href') or '') or [None, None])[1], 'title': part(lambda c: c['tag'] == 'b'),
                              'tag': part(lambda c: 'tag' in _cls(c)), 'x': part(lambda c: c['tag'] == 'span' and not _cls(c))})
            out.append({'t': 'cards', 'items': cards})
        elif 'note' in cls:
            out.append({'t': 'note', 'kind': 'warn' if 'warn' in cls else 'tip', 'b': _blocks(n['c'])})
        else:
            out += _blocks(n['c'])
    flush()
    return out


def _find(n, tag):
    out = []
    for c in n['c']:
        if not isinstance(c, str):
            out += [c] if c['tag'] == tag else _find(c, tag)
    return out


def _page_blocks(template, values, section=None):
    """The body of a web page as blocks; `section`: only the <section data-lang=...> in this language."""
    t = current_app.jinja_env.get_template(template)
    values = dict(values)
    current_app.update_template_context(values)
    tree = _Tree()
    tree.feed(''.join(t.blocks['body'](t.new_context(values))))
    nodes = tree.root['c']
    if section:
        found = [s for s in _find(tree.root, 'section') if s['a'].get('data-lang') == section]
        nodes = found[0]['c'] if found else nodes
    return _blocks(nodes)


@bp.route('/api/m/guides')
def guides():
    return jsonify(items=[{'slug': p['slug'], 'name': p['short'], 'title': p['title'], 'about': p['summary']} for p in A.DOC_PAGES])


@bp.route('/api/m/guides/<slug>')
def guide(slug):
    page = next((p for p in A.DOC_PAGES if p['slug'] == slug), None) or abort(404)
    return jsonify(slug=slug, title=page['title'], about=page['summary'], blocks=_page_blocks(f'docs/{slug}.html', A._docs_values()))


@bp.route('/api/m/privacy')
def privacy():
    blocks = _page_blocks('legal/privacy.html', A._privacy_values(), section=g.get('lang') or 'en')
    title = ''.join(s['x'] for s in blocks[0]['s']) if blocks and blocks[0]['t'] == 'h' else 'Privacy policy'
    return jsonify(title=title, blocks=blocks[1:] if blocks and blocks[0]['t'] == 'h' else blocks)


# ---------------------------------------------------------------- a forgotten password
@bp.route('/api/m/forgot', methods=['POST'])
def forgot():
    email = str(_body().get('email') or '').strip()
    if len(email) > 120 or not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return _err(tr('Enter a valid email address.'), 400)
    _, message, _ = _web(A.forgot_password, {'email': email})
    return jsonify(ok=True, message=message or tr('If an account uses that email, we sent a reset link.'))


# ---------------------------------------------------------------- my profile (myprofile.py has the rules)
def _profile_json(me):
    return {'username': me.username, 'email': me.email, 'language': me.language or 'en', 'role': me.role,
            'business': me.tenant.name if me.tenant else None, 'created': _iso(me.created_at), 'last_login': _iso(me.last_login),
            'acting': bool(session.get('impersonator_id'))}


@bp.route('/api/m/profile')
def profile():
    return jsonify(profile=_profile_json(_need_login()))


@bp.route('/api/m/profile', methods=['POST'])
def profile_save():
    import myprofile
    me, d = _need_login(), _body()
    problem = myprofile.change_username(me, str(d.get('username') or me.username)[:64])
    if problem:
        return _err(problem, 400)
    if d.get('language') in A.i18n.LANGS and d['language'] != me.language:
        me.language = d['language']
        db.session.commit()
    return jsonify(ok=True, message=tr('Profile saved.'), profile=_profile_json(me))


@bp.route('/api/m/profile/password', methods=['POST'])
def profile_password():
    import myprofile
    me, d = _need_login(), _body()
    problem = myprofile.change_password(me, str(d.get('current') or '')[:200], str(d.get('new') or '')[:200])
    if problem:
        return _err(problem, 400)
    # the old token stops working (it carries a key of the old password): this phone gets a new one
    return jsonify(ok=True, message=tr('Password changed. Other phones and computers were signed out.'), token=M._business_token(me))


@bp.route('/api/m/profile/email', methods=['POST'])
def profile_email():
    import myprofile
    me, d = _need_login(), _body()
    problem, message = myprofile.ask_email_change(me, str(d.get('email') or ''), str(d.get('password') or '')[:200])
    if problem:
        return _err(problem, 400)
    return jsonify(ok=True, message=message)
