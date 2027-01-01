from flask import Flask, render_template, redirect, url_for, flash, request, jsonify, abort, session, g, has_request_context, make_response, Response, send_file
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from config import Config
from models import WalletDeposit, Notification, PushDevice, DeletionRequest, Expense, SiteAddress, voucher_sites, Outage, OutageCredit, db, RuijieUsage, SmsCampaign, SmsContact, Offer, BillingPlan, SubscriptionPayment, SessionKick, Withdrawal, PlatformWithdrawal, AgentWithdrawal, VpnServer, Router, Admin, Plan, PlanAttribute, RadUser, RadCheck, RadReply, RadUserGroup, RadGroupCheck, RadGroupReply, RadAcct, Nas, RadPostAuth, Voucher, Package, Payment, Tenant, Gateway, Site, WifidogSession, PlatformSetting, SmsCharge, RateEvent, OmadaCounter
from forms import LoginForm, AdminForm, PlanForm, PlanAttributeForm, UserForm, NasForm, SearchForm, VoucherGenerateForm, PackageForm, SignupForm, EmailForm, ResetPasswordForm, TenantSettingsForm, TeamMemberForm, GatewayForm, PaymentSettingsForm, WithdrawalForm, PortalSettingsForm
from flask_wtf.csrf import generate_csrf, validate_csrf
from wtforms.validators import ValidationError
from sqlalchemy import func, or_, and_, not_, desc, text, true
from sqlalchemy.exc import IntegrityError
import clickpesa
import payments as paylib   # (app has a route called payments)
import snippe
from gateway import portal_ui
from sms import send_sms_async, is_configured as sms_is_configured
import i18n
import safetext
from i18n import tr
from models import format_minutes
import radclient
import threading
import calendar
import math
import os
import secretbox
import omada
import unifi
import ruijie
import routeros
import migrations
import push
import agents
from mailer import send_mail
from tenancy import (current_tenant, tenant_id, scoped, owned_or_404, tenant_usernames, role_required, superadmin_required,
                     tenant_sites, current_site, site_for_new_things)
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
import hashlib
import html
import base64
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
import subprocess
import secrets
import hmac
import logging
import re
from functools import wraps
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
import ipaddress
from decimal import Decimal
from urllib.parse import urlparse, parse_qs, urlencode, quote
import socket
import time
import struct
import json
import io
import csv
import zipfile
import sys
import click

app = Flask(__name__)
app.config.from_object(Config)

# Initialize extensions
db.init_app(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Please log in to access this page.'
login_manager.localize_callback = tr


@login_manager.user_loader
def load_user(user_id):
    return Admin.query.get(int(user_id))


app.jinja_env.globals['_'] = tr

# Platform numbers the platform admin changes in Platform: Billing (saved as PlatformSetting 'cfg:<NAME>');
# without a saved value, the server's .env value applies.
PLATFORM_KNOBS = (
    ('TRIAL_DAYS', 'Free trial for new businesses (days)', int, 0, 365),
    ('PLATFORM_FEE_PERCENT', 'SafeNet Pay fee on sales (%)', float, 0, 50),
    ('SNIPPE_FEE_PERCENT', "Snippe fee added to guests' payments (%)", float, 0, 10),
    ('SMS_PRICE', 'Price of one SMS to guests (TZS)', int, 0, 1000),
    ('MIN_WITHDRAWAL', 'Minimum withdrawal (TZS)', int, 0, 10_000_000),
    ('BILLING_GRACE_DAYS', 'Days Wi-Fi keeps working after a subscription ends', int, 0, 60),
    ('CLICKPESA_PAYOUTS', 'ClickPesa payouts (Lipa Namba withdrawals)', int, 0, 1),
)
_KNOB_DEFAULTS = {key: getattr(Config, key) for key, *_ in PLATFORM_KNOBS}
_knobs_loaded_at = [0.0]
NETWORK_MIN_MAX = 1_000_000      # highest minimum the platform admin may set for a network (TZS)


def _apply_platform_settings(force=False):
    """Use the saved platform numbers (re-read at most every 30 s per worker, so every worker follows a change)."""
    if not force and time.time() - _knobs_loaded_at[0] < 30:
        return
    _knobs_loaded_at[0] = time.time()
    try:
        rows = {r.key: r.value for r in PlatformSetting.query.filter(PlatformSetting.key.in_([f'cfg:{k}' for k, *_ in PLATFORM_KNOBS]))}
        mins = {r.key[7:]: r.value for r in PlatformSetting.query.filter(PlatformSetting.key.like('netmin:%'))}
    except Exception:
        db.session.rollback()
        return
    # smallest payment per mobile-money network, set in Platform: Billing (else the built-in one, e.g. Yas 1,000)
    Config.NETWORK_MIN_SAVED = {k: int(v) for k, v in mins.items() if k in portal_ui.NETWORKS and (v or '').isdigit()}
    for key, _label, kind, _lo, _hi in PLATFORM_KNOBS:
        raw = rows.get(f'cfg:{key}')
        try:
            value = kind(raw) if raw not in (None, '') else _KNOB_DEFAULTS[key]
        except ValueError:
            value = _KNOB_DEFAULTS[key]
        setattr(Config, key, value)
        app.config[key] = value


@app.before_request
def platform_settings_current():
    _apply_platform_settings()
app.jinja_env.globals['platform_host'] = Config.PUBLIC_URL.split('://', 1)[-1]


@app.before_request
def pick_language():
    """Dashboard language: the user's choice, or before login the one remembered in a cookie."""
    lang = current_user.language if current_user.is_authenticated else request.cookies.get('sn_lang')
    g.lang = lang if lang in i18n.LANGS else 'en'


@app.route('/language', methods=['POST'])
def set_language():
    """Switch the dashboard between English and Kiswahili."""
    _check_csrf()
    lang = request.form.get('lang') if request.form.get('lang') in i18n.LANGS else 'en'
    if current_user.is_authenticated and current_user.language != lang:
        current_user.language = lang
        db.session.commit()
    back = request.form.get('next') or ''
    resp = redirect(back if back.startswith('/') and not back.startswith('//') else url_for('dashboard'))
    resp.set_cookie('sn_lang', lang, max_age=31536000, samesite='Lax', secure=Config.SESSION_COOKIE_SECURE)
    return resp


# Context processor for global template variables
app.jinja_env.filters['minutes'] = format_minutes      # 1440 -> '1 day'


def _bitrate(bps):
    """12300000 -> '12.3 Mbps'"""
    if bps is None:
        return '–'
    return f'{bps / 1e6:.1f} Mbps' if bps >= 1e6 else f'{bps / 1e3:.0f} kbps'


def _uptime(seconds):
    """273900 -> '3d 4h'"""
    if seconds is None:
        return '–'
    d, h, m = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    return f'{d}d {h}h' if d else f'{h}h {m}m' if h else f'{m}m'


app.jinja_env.filters['bitrate'] = _bitrate
app.jinja_env.filters['uptime'] = _uptime
app.jinja_env.filters['local'] = lambda dt, fmt='%Y-%m-%d %H:%M': local_time(dt, fmt)   # UTC -> viewer's time


@app.context_processor
def inject_globals():
    tenant = current_tenant() if current_user.is_authenticated else None
    return {
        'app_name': 'SafeNet',
        'supported_vendors': Config.SUPPORTED_VENDORS,
        'csrf_token': generate_csrf,
        'tenant': tenant,
        'viewing_other_tenant': bool(tenant and current_user.is_authenticated and tenant.id != current_user.tenant_id),
        'impersonating': current_user.is_authenticated and bool(session.get('impersonator_id')),
        'signup_enabled': Config.SIGNUP_ENABLED,
        'billing': billing_state(tenant) if tenant else None,
        'sites': tenant_sites(tenant.id) if tenant else [],
        'site': current_site() if tenant else None,
        'lang': i18n.current(),
    }


BILLING_ENDPOINTS = {'billing', 'billing_pay', 'billing_payment', 'billing_payment_status', 'logout', 'static',
                     'profile.page', 'profile.confirm_email'}


app.before_request(agents.guard)          # first: an agent has no business, so the rules below are not for them


@app.before_request
def block_suspended_tenants():
    if current_user.is_authenticated and not current_user.is_superadmin and not current_user.is_agent:
        tenant = current_user.tenant
        if session.get('impersonator_id'):
            if request.endpoint in ('logout', 'stop_impersonating'):
                return None
            if tenant is not None and tenant.status == 'suspended':
                flash(f'{tenant.name} is suspended, so its owner cannot use SafeNet.', 'warning')
                return redirect(url_for('stop_impersonating'))
        if tenant is None or tenant.status == 'suspended' or not current_user.is_active:
            if (request.endpoint or '').startswith('mobile.'):
                return jsonify(error=tr('This account is suspended. Please contact support.')), 401
            logout_user()
            flash(tr('This account is suspended. Please contact support.'), 'danger')
            return redirect(url_for('login'))
        if tenant_blocked(tenant) and request.endpoint not in BILLING_ENDPOINTS:
            if (request.endpoint or '').startswith('mobile.'):
                if request.endpoint in mobile_api.EXPIRED_OK:
                    return None
                return jsonify(error=tr('Your SafeNet subscription has expired and your Wi-Fi is paused. Renew to continue.'), expired=True), 402
            flash(tr('Your SafeNet subscription has expired and your Wi-Fi is paused. Renew to continue.'), 'danger')
            return redirect(url_for('billing'))


# Partners / shareholders (role "viewer"): read-only pages only; a partner limited to one
# site also doesn't see the business-wide pages (earnings balance, all sites, customer accounts).
VIEWER_PAGES = {'dashboard', 'live', 'api_live', 'payments', 'accounting', 'accounting_detail', 'vouchers',
                'docs', 'logout', 'static', 'landing', 'stop_impersonating', 'portal', 'portal_logo', 'set_language', 'expenses', 'expenses_csv',
                'finance_report', 'finance_report_pdf', 'profile.page', 'profile.confirm_email'}
VIEWER_BUSINESS_PAGES = VIEWER_PAGES | {'earnings', 'sites_page', 'users', 'auth_logs', 'switch_site'}
VIEWER_CHANGES = {'switch_site', 'stop_impersonating', 'set_language', 'profile.page'}      # the only POSTs a partner may make


@app.before_request
def partners_are_read_only():
    if not (current_user.is_authenticated and getattr(current_user, 'is_viewer', False)):
        return None
    allowed = VIEWER_PAGES if current_user.site_id else VIEWER_BUSINESS_PAGES
    if (request.endpoint or '').startswith('mobile.'):      # the mobile app's API checks each change itself
        return None
    if request.endpoint in allowed and (request.method in ('GET', 'HEAD') or request.endpoint in VIEWER_CHANGES):
        return None
    if request.path.startswith('/api/'):
        return jsonify(error=tr('Your account can view only.')), 403
    flash(tr('Your account can view but not change anything.'), 'info')
    return redirect(url_for('dashboard'))


# Error handlers
@app.after_request
def security_headers(resp):
    """Admin pages can't be framed by other sites (the portal preview frames our own page), browsers don't guess
    content types, and HTTPS is remembered."""
    resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    resp.headers.setdefault('Content-Security-Policy', "frame-ancestors 'self'")
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    if request.headers.get('X-Forwarded-Proto', request.scheme) == 'https':
        resp.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    if GUEST_API_PATH.match(request.path):
        # the guest app's API is also called from login pages on other sites (SafeNet's page on Ruijie Cloud);
        # it uses no cookies, only the tokens in each request
        resp.headers['Access-Control-Allow-Origin'] = '*'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        resp.headers['Access-Control-Max-Age'] = '86400'
    return resp


GUEST_API_PATH = re.compile(r'^/app/[^/]+/api/')


@app.errorhandler(404)
def not_found_error(error):
    return render_template('errors/404.html'), 404


@app.errorhandler(500)
def internal_error(error):
    db.session.rollback()
    return render_template('errors/500.html'), 500


def _client_ip():
    """The visitor's address. Through the proxy (a private address), it's the last X-Forwarded-For entry,
    which the proxy itself adds; a direct visitor's own header is ignored."""
    remote = request.remote_addr or ''
    try:
        behind_proxy = not ipaddress.ip_address(remote).is_global
    except ValueError:
        behind_proxy = False
    forwarded = [p.strip() for p in (request.headers.get('X-Forwarded-For') or '').split(',') if p.strip()]
    return (forwarded[-1] if behind_proxy and forwarded else remote)[:64]


_site_seen_cache = {}       # (site, ip) -> when this worker last wrote it


def _site_seen(site_id):
    """Remember the public address this request came from as one of the site's (see SiteAddress). Cheap: once per
    10 minutes per site and address per worker; never fails the request."""
    if not site_id:
        return
    ip = _client_ip()
    try:
        if not ipaddress.ip_address(ip).is_global:
            return
    except ValueError:
        return
    now = time.time()
    if now - _site_seen_cache.get((site_id, ip), 0) < 600:
        return
    _site_seen_cache[(site_id, ip)] = now
    try:
        with db.engine.begin() as conn:
            done = conn.execute(text('UPDATE site_addresses SET seen_at = :t, hits = hits + 1 WHERE site_id = :s AND ip = :i'),
                                {'t': datetime.utcnow(), 's': site_id, 'i': ip}).rowcount
            if not done:
                conn.execute(text('INSERT INTO site_addresses (site_id, ip, seen_at, hits) VALUES (:s, :i, :t, 1)'),
                             {'t': datetime.utcnow(), 's': site_id, 'i': ip})
    except Exception:
        log.warning('remembering the address of site %s failed', site_id, exc_info=True)


def _rate_limited(kind, key, limit, minutes):
    """True if `key` already had `limit` attempts of this kind in the last `minutes`."""
    since = datetime.utcnow() - timedelta(minutes=minutes)
    return RateEvent.query.filter(RateEvent.kind == kind, RateEvent.key == key[:128], RateEvent.created_at >= since).count() >= limit


def _rate_hit(kind, *keys):
    """Count an attempt (and now and then forget old ones). Commits."""
    for key in keys:
        db.session.add(RateEvent(kind=kind, key=key[:128]))
    if secrets.randbelow(50) == 0:
        RateEvent.query.filter(RateEvent.created_at < datetime.utcnow() - timedelta(days=1)).delete(synchronize_session=False)
    db.session.commit()


LOGIN_LIMITS = (('user', 10), ('ip', 30))      # failed logins per 15 minutes, per account and per address


# Authentication routes
@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    
    form = LoginForm()
    if form.validate_on_submit():
        user_key, ip_key = f'user:{form.username.data.strip().lower()}', f'ip:{_client_ip()}'
        if _rate_limited('login', user_key, LOGIN_LIMITS[0][1], 15) or _rate_limited('login', ip_key, LOGIN_LIMITS[1][1], 15):
            flash(tr('Too many failed attempts. Please wait 15 minutes, or reset your password.'), 'danger')
            return render_template('auth/login.html', form=form), 429
        admin = Admin.query.filter_by(username=form.username.data).first()
        if admin is None and '@' in form.username.data:
            admin = Admin.query.filter(func.lower(Admin.email) == form.username.data.strip().lower()).first()
        if admin and admin.check_password(form.password.data):
            if not admin.is_active:
                flash(tr('Your account has been disabled.'), 'danger')
                return redirect(url_for('login'))
            if not admin.email_verified_at:
                return render_template('auth/verify_notice.html', email=admin.email, form=EmailForm(email=admin.email))
            if (admin.is_agent and agents.selling(admin.agent) is None) or (
                    not admin.is_superadmin and admin.tenant and admin.tenant.status == 'suspended'):
                flash(tr('This account is suspended. Please contact support.'), 'danger')
                return redirect(url_for('login'))
            
            admin.last_login = datetime.utcnow()
            db.session.commit()
            login_user(admin)
            myprofile.remember_password(admin)
            
            next_page = request.args.get('next', '')
            if not next_page.startswith('/') or next_page.startswith('//'):
                next_page = url_for('dashboard')
            return redirect(next_page)
        else:
            _rate_hit('login', user_key, ip_key)
            flash(tr('Invalid username or password.'), 'danger')
    
    return render_template('auth/login.html', form=form)


@app.route('/logout')
@login_required
def logout():
    if session.get('impersonator_id'):
        return _end_impersonation()
    session.pop('tenant_id', None); session.pop('site_id', None)
    logout_user()
    flash(tr('You have been logged out.'), 'info')
    return redirect(url_for('login'))


# Dashboard
@app.route('/')
def landing():
    """Public home page of the SafeNet platform (pricing from Platform: Billing)."""
    return landing_page(agents.visitor_agent())


def landing_page(agent=None):
    """The home page, with `agent`'s plan prices and contacts when someone came through their link."""
    plans = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.sort_order, BillingPlan.price).all()
    home = Tenant.query.filter_by(slug=migrations.DEFAULT_TENANT_SLUG).first()
    return render_template('landing.html', plans=plans, prices=agents.prices_for(plans, agent), agent=agent, trial_days=Config.TRIAL_DAYS,
                           networks=[n['name'] for n in payment_networks()],
                           support_phone=(home.support_phone if home else None) or Config.HOTSPOT_SUPPORT,
                           contact_email=Config.MAIL_USERNAME or Config.ADMIN_EMAIL,
                           signup_enabled=Config.SIGNUP_ENABLED, year=datetime.utcnow().year,
                           fee_percent='{:g}'.format(float(Config.PLATFORM_FEE_PERCENT)), sms_price=Config.SMS_PRICE)


def _site_filters(tid, site):
    """Query filters limiting sessions, payments and vouchers to one site (None = all sites)."""
    mine = RadAcct.username.in_(tenant_usernames(tid))
    if site is None:
        return {'sessions': lambda q: q.filter(mine), 'payments': lambda q: q, 'vouchers': lambda q: q,
                'devices': lambda q: q}
    def names(sid):
        q = db.session.query(Gateway.name).filter(Gateway.tenant_id == tid)
        found = [n for (n,) in (q.filter(Gateway.site_id == sid) if sid else q)]
        site_ids = [sid] if sid else [x.id for x in tenant_sites(tid)]
        return found + [f'{kind}-{i}' for i in site_ids for kind in ('omada', 'wifidog', 'ruijie', 'unifi')]

    def ips(sid):
        q = db.session.query(Nas.nasname).filter(Nas.tenant_id == tid)
        return [n for (n,) in (q.filter(Nas.site_id == sid) if sid else q)]

    here = or_(RadAcct.calledstationid.in_(names(site.id) or ['-']), RadAcct.nasipaddress.in_(ips(site.id) or ['-']))
    if site.id == tenant_sites(tid)[0].id:
        # The main site also gets sessions from devices SafeNet doesn't know (e.g. an older shared gateway key)
        here = or_(here, not_(or_(RadAcct.calledstationid.in_(names(None) or ['-']), RadAcct.nasipaddress.in_(ips(None) or ['-']))))
    return {'sessions': lambda q: q.filter(mine, here),
            'payments': lambda q: q.filter(Payment.site_id == site.id),
            'vouchers': lambda q: q.filter(or_(Voucher.site_id == site.id, Voucher.sites.any(Site.id == site.id))),
            'devices': lambda q: q.filter_by(site_id=site.id)}


def _collected(tid, site, since, until=None):
    """Money in (online payments + cash vouchers first used) between two times."""
    view = _site_filters(tid, site)
    pay = view['payments'](Payment.query.filter(Payment.tenant_id == tid, Payment.status == 'paid', Payment.paid_at >= since))
    cash = view['vouchers'](Voucher.query.filter(Voucher.tenant_id == tid, Voucher.first_used_at >= since,
                                                 Voucher.batch != 'online-payments', Voucher.price.isnot(None)))
    if until is not None:
        pay, cash = pay.filter(Payment.paid_at < until), cash.filter(Voucher.first_used_at < until)
    online = Decimal(str(pay.with_entities(func.coalesce(func.sum(Payment.amount), 0)).scalar()))
    vouchers = Decimal(str(cash.with_entities(func.coalesce(func.sum(Voucher.price), 0)).scalar()))
    return {'online': online, 'vouchers': vouchers, 'total': online + vouchers,
            'online_count': pay.count(), 'voucher_count': cash.count()}


def _session_where(row, tid):
    """Readable place of a session: 'Omada · Mwenge', 'Ruijie · Mwenge', a gateway name or router IP."""
    where = row.calledstationid or row.nasipaddress or ''
    kind, _, sid = where.partition('-')
    if kind in ('omada', 'wifidog', 'ruijie', 'unifi') and sid.isdigit():
        site = db.session.get(Site, int(sid))
        if site is not None and site.tenant_id == tid:
            return f"{ {'omada': 'Omada', 'wifidog': 'WiFiDog', 'ruijie': 'Reyee', 'unifi': 'UniFi'}[kind]} · {site.name}"
    return where


def _device_state(last_seen, now):
    if not last_seen:
        return 'offline'
    age = (now - last_seen).total_seconds()
    return 'online' if age < 180 else ('degraded' if age < 900 else 'offline')


DOCS = [
    # slug, short name, icon, title, summary
    ('start', 'Start here', 'bi-signpost-split', 'Connect your Wi-Fi to SafeNet',
     'Pick the setup that matches the equipment you have, then follow its step-by-step guide.'),
    ('omada', 'TP-Link Omada (EAP)', 'bi-wifi', 'TP-Link Omada access points',
     'EAP225 and other Omada access points: plug in, point them to SafeNet, and sell internet. No extra box needed.'),
    ('unifi', 'UniFi (Ubiquiti)', 'bi-router', 'Ubiquiti UniFi access points',
     "UniFi access points with SafeNet's UniFi controller or your own: SafeNet login page, mobile money and vouchers."),
    ('ruijie', 'Ruijie (RG-AP)', 'bi-broadcast-pin', 'Ruijie access points',
     'Ruijie enterprise access points (RG-AP820-L and others) connect straight to SafeNet with WiFiDog. Just the access point and internet.'),
    ('wifidog', 'OpenWrt, Cudy, Comfast…', 'bi-router-fill', 'OpenWrt, Cudy, Comfast, Wavlink and other WiFiDog routers',
     'Routers and access points with WiFiDog connect straight to SafeNet. Which brands work and how to set each one up.'),
    ('reyee', 'Reyee (RG-RAP6262)', 'bi-cloud', 'Reyee access points, from the box to the first sale',
     'RG-RAP6262 and other Reyee access points with Ruijie Cloud: power on, add to Ruijie Cloud, connect SafeNet, upload the login page.'),
    ('radius-aps', 'Grandstream, Cambium…', 'bi-hdd-rack', 'Grandstream, Cambium and other RADIUS access points',
     'Access points with an external login page and RADIUS: SafeNet login page, mobile money and vouchers.'),
    ('gateway', 'SafeNet gateway box', 'bi-hdd-network', 'SafeNet gateway box with any access point',
     'A small Linux computer between the internet and any access point. Every SafeNet feature, with any brand of Wi-Fi.'),
    ('mikrotik', 'MikroTik', 'bi-router', 'MikroTik routers',
     'Connect a MikroTik hotspot to SafeNet with one script. Vouchers, customer accounts and speed limits.'),
    ('other-routers', 'Other routers', 'bi-diagram-3', 'Other routers (RADIUS)',
     'Any router or controller that can check logins with a RADIUS server.'),
    ('selling', 'Start selling', 'bi-bag-check', 'After connecting: start selling',
     'Packages, the login page, vouchers and payments: what to set up once your Wi-Fi is connected.'),
    ('troubleshooting', 'Troubleshooting', 'bi-life-preserver', 'Troubleshooting',
     'The common problems, what causes them and how to fix them.'),
]
DOC_PAGES = [dict(zip(('slug', 'short', 'icon', 'title', 'summary'), d)) for d in DOCS]


@app.route('/docs')
@app.route('/docs/<slug>')
def docs(slug='start'):
    """Public setup guides (no login needed, so installers can follow them too)."""
    index = {p['slug']: i for i, p in enumerate(DOC_PAGES)}
    if slug not in index:
        abort(404)
    i = index[slug]
    return render_template(f'docs/{slug}.html', pages=DOC_PAGES, page=DOC_PAGES[i],
                           prev=DOC_PAGES[i - 1] if i > 0 else None,
                           next=DOC_PAGES[i + 1] if i + 1 < len(DOC_PAGES) else None, **_docs_values())


def _docs_values():
    """The addresses, ports and names the guides show (here and in the mobile app)."""
    home = Tenant.query.filter_by(slug=migrations.DEFAULT_TENANT_SLUG).first()
    public = Config.PUBLIC_URL or request.host_url.rstrip('/')
    return dict(wifidog_base=Config.WIFIDOG_BASE, sms_price=Config.SMS_PRICE,
                wifidog_host=urlparse(Config.WIFIDOG_BASE).hostname, wifidog_port=urlparse(Config.WIFIDOG_BASE).port or 80,
                server_ip=_server_ip(),
                unifi_inform_url=Config.UNIFI_INFORM_URL, unifi_portal_host=Config.UNIFI_PORTAL_HOST, unifi_portal_ip=_unifi_portal_ip(),
                public_url=public, public_host=urlparse(public).hostname or request.host,
                omada_host=Config.OMADA_HOSTED_HOST, omada_hosted=_omada_hosted_available(),
                repo_url='https://github.com/Kelvin-Charles/safenet.git',
                support=(home.support_phone if home else None) or Config.HOTSPOT_SUPPORT)


@app.route('/dashboard')
@login_required
def dashboard():
    tid, tenant, site = tenant_id(), current_tenant(), current_site()
    _omada_sync_soon()
    view = _site_filters(tid, site)
    now = datetime.utcnow()
    midnight = _local_midnight_utc()
    offset = _local_offset()                                       # the viewer's local time - UTC
    now_local = now + offset
    month_start_local = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_start = month_start_local - offset
    last_seen = func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime)
    sessions = lambda: view['sessions'](RadAcct.query)

    # Devices (gateways + VPN routers) and their health
    devices = []
    for gw in view['devices'](scoped(Gateway)).order_by(Gateway.name):
        devices.append({'name': gw.name, 'kind': tr('Gateway'), 'site': gw.site_id, 'last': gw.last_seen_at,
                        'state': _device_state(gw.last_seen_at, now) if gw.is_active else 'offline', 'where': gw.name})
    for r in view['devices'](scoped(Router)).order_by(Router.name):
        devices.append({'name': r.name, 'kind': 'MikroTik' if r.vendor == 'mikrotik' else tr('Router'), 'site': r.site_id,
                        'last': r.last_handshake_at, 'state': _device_state(r.last_handshake_at, now) if r.is_active else 'offline',
                        'where': r.tunnel_ip})
    for st in ([site] if site else tenant_sites(tid)):
        if st.wifidog_enabled:
            devices.append({'name': tr('{site} access points', site=st.name), 'kind': 'Ruijie / WiFiDog', 'site': st.id, 'last': st.wifidog_seen_at,
                            'state': _device_state(st.wifidog_seen_at, now), 'where': f'wifidog-{st.id}'})
    online_now = sessions().filter(RadAcct.acctstoptime.is_(None), last_seen >= now - timedelta(minutes=LIVE_STALE_MINUTES))
    per_device = dict(online_now.with_entities(RadAcct.calledstationid, func.count()).group_by(RadAcct.calledstationid).all())
    per_ip = dict(online_now.with_entities(RadAcct.nasipaddress, func.count()).group_by(RadAcct.nasipaddress).all())
    for d in devices:
        d['users'] = per_device.get(d['where'], 0) or per_ip.get(d['where'], 0)
    health = {k: sum(1 for d in devices if d['state'] == k) for k in ('online', 'degraded', 'offline')}
    last_telemetry = max((d['last'] for d in devices if d['last']), default=None)

    users_online = online_now.count()
    via_hotspot = online_now.filter(RadAcct.username.in_(db.session.query(Voucher.code).filter(Voucher.tenant_id == tid))).count()

    # Traffic
    today_rows = sessions().filter(or_(RadAcct.acctstoptime.is_(None), RadAcct.acctstoptime >= midnight),
                                   last_seen >= midnight)
    down_today, up_today = today_rows.with_entities(func.coalesce(func.sum(RadAcct.acctoutputoctets), 0),
                                                    func.coalesce(func.sum(RadAcct.acctinputoctets), 0)).one()
    down_today, up_today = int(down_today), int(up_today)
    total_bytes = int(sessions().with_entities(func.coalesce(func.sum(func.coalesce(RadAcct.acctinputoctets, 0)
                                                                      + func.coalesce(RadAcct.acctoutputoctets, 0)), 0)).scalar())
    since_midnight = max(1, (now - midnight).total_seconds())
    hours = []
    for i in range(24):
        start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23 - i)
        hours.append({'label': (start + offset).strftime('%H:00'), 'start': start, 'down': 0, 'up': 0})
    for last, down, up in sessions().filter(last_seen >= hours[0]['start']).with_entities(
            last_seen, RadAcct.acctoutputoctets, RadAcct.acctinputoctets).limit(20000):
        idx = int((last - hours[0]['start']).total_seconds() // 3600)
        if 0 <= idx < 24:
            hours[idx]['down'] += down or 0
            hours[idx]['up'] += up or 0
    peak = max([h['down'] + h['up'] for h in hours] + [1])

    # Money
    today = _collected(tid, site, midnight)
    period = _collected(tid, site, month_start)
    all_time = _collected(tid, site, datetime(2000, 1, 1))
    fees = view['payments'](Payment.query.filter(Payment.tenant_id == tid, Payment.status == 'paid', Payment.paid_at >= month_start)) \
        .with_entities(func.coalesce(func.sum(Payment.fee_amount), 0)).scalar()
    _, earned, withdrawn = tenant_balance(tid)
    balance = withdrawable(tid)                 # shown as ready to withdraw
    days = []
    for i in range(7):
        day_start = midnight - timedelta(days=6 - i)
        c = _collected(tid, site, day_start, day_start + timedelta(days=1))
        days.append({'label': (day_start + offset).strftime('%a'), 'date': (day_start + offset).strftime('%d %b'), 'total': c['total']})
    week_total = sum(d['total'] for d in days)
    day_peak = max([d['total'] for d in days] + [Decimal(1)])

    # Sites split (all-sites view)
    site_split = []
    if site is None:
        for s_ in tenant_sites(tid):
            site_split.append({'site': s_, 'total': _collected(tid, s_, month_start)['total']})

    # Subscribers
    users = scoped(RadUser)
    soon = now + timedelta(days=3)
    subs = {
        'active': users.filter(RadUser.is_active.is_(True), or_(RadUser.expires_at.is_(None), RadUser.expires_at > soon)).count(),
        'expiring': users.filter(RadUser.is_active.is_(True), RadUser.expires_at > now, RadUser.expires_at <= soon).count(),
        'expired': users.filter(RadUser.is_active.is_(True), RadUser.expires_at <= now).count(),
        'disabled': users.filter(RadUser.is_active.is_(False)).count(),
    }
    subs['total'] = sum(subs.values())

    # Recent connections
    recent = sessions().order_by(desc(last_seen)).limit(10).all()
    codes = {v.code: v for v in scoped(Voucher).filter(Voucher.code.in_([r.username for r in recent]))} if recent else {}
    cutoff = now - timedelta(minutes=LIVE_STALE_MINUTES)
    recent_rows = [{'user': r.username, 'mac': r.callingstationid, 'ip': r.framedipaddress,
                    'access': (tr('Voucher') if r.username in codes else tr('Account')) + (f' · {r.groupname}' if r.groupname else ''),
                    'router': _session_where(r, tid), 'last': r.acctupdatetime or r.acctstarttime,
                    'online': r.acctstoptime is None and (r.acctupdatetime or r.acctstarttime) >= cutoff} for r in recent]

    # Alerts
    alerts = []
    for d in devices:
        if d['state'] == 'offline':
            alerts.append(('danger', tr('{kind} {name} is offline (last seen {when})', kind=d['kind'], name=d['name'],
                                        when=f"{(d['last'] + offset):%d %b %H:%M}") if d['last'] else
                           tr('{kind} {name} is offline (never connected)', kind=d['kind'], name=d['name'])))
        elif d['state'] == 'degraded':
            alerts.append(('warning', tr('{kind} {name} has not reported for a few minutes', kind=d['kind'], name=d['name'])))
    stuck = view['payments'](scoped(Payment).filter(Payment.status == 'pending', Payment.created_at < now - timedelta(minutes=10))).count()
    if stuck:
        alerts.append(('warning', tr('{n} mobile-money payments still pending after 10 minutes', n=stuck) if stuck > 1 else
                         tr('{n} mobile-money payment still pending after 10 minutes', n=stuck)))
    failed = view['payments'](scoped(Payment).filter(Payment.status == 'failed', Payment.created_at >= midnight)).count()
    if failed:
        alerts.append(('info', tr('{n} payments failed today', n=failed) if failed > 1 else tr('{n} payment failed today', n=failed)))
    if subs['expiring']:
        alerts.append(('info', tr('{n} customer accounts expire within 3 days', n=subs['expiring']) if subs['expiring'] > 1 else
                      tr('{n} customer account expire within 3 days', n=subs['expiring'])))

    hour = now_local.hour
    greeting = tr('Good morning') if hour < 12 else (tr('Good afternoon') if hour < 17 else tr('Good evening'))
    return render_template('dashboard.html', greeting=greeting, site=site, devices=devices, mikrotiks=_mikrotik_cards(tid, site), health=health,
                           last_telemetry=last_telemetry, users_online=users_online, via_hotspot=via_hotspot,
                           down_today=down_today, up_today=up_today, total_bytes=total_bytes,
                           avg_rate=(down_today + up_today) / since_midnight, hours=hours, peak=peak,
                           today=today, period=period, all_time=all_time, fees=Decimal(str(fees)),
                           balance=balance, withdrawn=withdrawn, days=days, week_total=week_total, day_peak=day_peak,
                           site_split=site_split, subs=subs, recent=recent_rows, alerts=alerts, offset=offset,
                           period_label=f"{month_start_local:%d %b %Y} – {now_local:%d %b %Y}",
                           currency=tenant.currency, now=now, platform_mode=tenant.payment_mode == 'platform')


# User management routes
@app.route('/users')
@login_required
def users():
    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '', type=str)
    
    query = scoped(RadUser)
    if search:
        query = query.filter(RadUser.username.like(f'%{search}%'))
    
    pagination = query.order_by(RadUser.created_at.desc()).paginate(
        page=page, per_page=Config.ITEMS_PER_PAGE, error_out=False
    )
    
    return render_template('users/list.html', pagination=pagination, search=search)


@app.route('/users/add', methods=['GET', 'POST'])
@login_required
def add_user():
    form = UserForm()
    form.plan_id.choices = [(0, tr('-- No Plan --'))] + [(p.id, p.name) for p in scoped(Plan).filter_by(is_active=True).all()]
    
    if form.validate_on_submit():
        if _plan_limit_reached(current_tenant(), 'customers'):
            flash(tr('Your plan does not allow more customers. Upgrade on the Billing page.'), 'warning')
            return redirect(url_for('users'))
        # Usernames are global in RADIUS: check every tenant's users and vouchers
        if _radius_username_taken(form.username.data):
            flash(tr('That username is already taken. Choose another.'), 'danger')
            return render_template('users/form.html', form=form, title=tr('Add User'))
        
        # Create RadUser
        user = RadUser(
            tenant_id=tenant_id(),
            username=form.username.data,
            plan_id=form.plan_id.data if form.plan_id.data > 0 else None,
            is_active=form.is_active.data,
            expires_at=form.expires_at.data,
            notes=form.notes.data,
            upload_speed=form.upload_speed.data if form.upload_speed.data else None,
            download_speed=form.download_speed.data if form.download_speed.data else None,
            data_cap=form.data_cap.data * 1073741824 if form.data_cap.data else None,  # Convert GB to bytes
            data_cap_period=form.data_cap_period.data if form.data_cap_period.data else None,
            last_reset=datetime.utcnow() if form.data_cap.data else None
        )
        db.session.add(user)
        
        # Create RadCheck entry for password
        radcheck = RadCheck(
            username=form.username.data,
            attribute='Cleartext-Password',
            op=':=',
            value=form.password.data
        )
        db.session.add(radcheck)
        
        # If plan is selected, create group mapping and apply attributes
        if form.plan_id.data and form.plan_id.data > 0:
            plan = scoped(Plan).filter_by(id=form.plan_id.data).first()
            if plan:
                # Create user-group mapping
                usergroup = RadUserGroup(
                    username=form.username.data,
                    groupname=plan.group_name,
                    priority=1
                )
                db.session.add(usergroup)
        
        db.session.commit()
        flash(tr('User {name} created successfully.', name=form.username.data), 'success')
        return redirect(url_for('users'))
    
    # Get NAS list for testing (empty for new users - they need to be saved first)
    nas_list = scoped(Nas).filter_by(is_active=True).all()
    return render_template('users/form.html', form=form, nas_list=nas_list, title=tr('Add User'))


@app.route('/users/edit/<int:user_id>', methods=['GET', 'POST'])
@login_required
def edit_user(user_id):
    user = owned_or_404(RadUser, user_id)
    form = UserForm(obj=user)
    form.plan_id.choices = [(0, tr('-- No Plan --'))] + [(p.id, p.name) for p in scoped(Plan).filter_by(is_active=True).all()]
    
    # Convert data_cap from bytes to GB for display (a posted form keeps what was typed)
    if request.method == 'GET' and user.data_cap:
        form.data_cap.data = int(user.data_cap / 1073741824)
    if request.method == 'GET' and user.data_cap_period:
        form.data_cap_period.data = user.data_cap_period
    
    # Get NAS list for testing
    nas_list = scoped(Nas).filter_by(is_active=True).all()
    
    if form.validate_on_submit():
        # Update RadUser
        user.plan_id = form.plan_id.data if form.plan_id.data > 0 else None
        if user.is_active and not form.is_active.data:
            disconnect_subscriber(user.tenant_id, user.username)
        user.is_active = form.is_active.data
        user.expires_at = form.expires_at.data
        user.notes = form.notes.data
        # Bandwidth limits
        user.upload_speed = form.upload_speed.data if form.upload_speed.data else None
        user.download_speed = form.download_speed.data if form.download_speed.data else None
        if form.data_cap.data:
            user.data_cap = form.data_cap.data * 1073741824  # Convert GB to bytes
            user.data_cap_period = form.data_cap_period.data if form.data_cap_period.data else 'monthly'
            # Set last_reset if not already set
            if not user.last_reset:
                user.last_reset = datetime.utcnow()
        else:
            user.data_cap = None
            user.data_cap_period = None
        
        # Update password if provided
        if form.password.data:
            radcheck = RadCheck.query.filter_by(username=user.username, attribute='Cleartext-Password').first()
            if radcheck:
                radcheck.value = form.password.data
            else:
                radcheck = RadCheck(
                    username=user.username,
                    attribute='Cleartext-Password',
                    op=':=',
                    value=form.password.data
                )
                db.session.add(radcheck)
        
        # Update group mapping
        RadUserGroup.query.filter_by(username=user.username).delete()
        if form.plan_id.data and form.plan_id.data > 0:
            plan = scoped(Plan).filter_by(id=form.plan_id.data).first()
            if plan:
                usergroup = RadUserGroup(
                    username=user.username,
                    groupname=plan.group_name,
                    priority=1
                )
                db.session.add(usergroup)
        
        db.session.commit()
        flash(tr('User {name} updated successfully.', name=user.username), 'success')
        return redirect(url_for('users'))
    
    return render_template('users/form.html', form=form, user=user, nas_list=nas_list, title=tr('Edit User'))


@app.route('/users/test-connection/<int:user_id>', methods=['POST'])
@login_required
def test_user_connection(user_id):
    """Test user RADIUS authentication against a NAS device"""
    _check_csrf()
    user = owned_or_404(RadUser, user_id)
    nas_id = request.json.get('nas_id') if request.is_json else request.form.get('nas_id', type=int)
    
    if not nas_id:
        if request.is_json:
            return jsonify({
                'success': False,
                'message': tr('Please select a NAS device to test against')
            }), 400
        flash(tr('Please select a NAS device to test against.'), 'danger')
        return redirect(url_for('edit_user', user_id=user_id))
    
    nas = owned_or_404(Nas, nas_id)
    
    # Get user password from radcheck
    radcheck = RadCheck.query.filter_by(
        username=user.username,
        attribute='Cleartext-Password'
    ).first()
    
    if not radcheck:
        if request.is_json:
            return jsonify({
                'success': False,
                'message': tr('User {name} does not have a password set', name=user.username)
            }), 400
        flash(tr('User {name} does not have a password set.', name=user.username), 'danger')
        return redirect(url_for('edit_user', user_id=user_id))
    
    password = radcheck.value
    
    try:
        # Test RADIUS authentication using radtest from FreeRADIUS container
        result = subprocess.run(
            ['docker', 'exec', 'safenet-radius', 'radtest', user.username, password, nas.nasname, '0', nas.secret],
            capture_output=True,
            text=True,
            timeout=10
        )
        
        if 'Access-Accept' in result.stdout:
            # If test successful, activate user if not already active
            was_inactive = not user.is_active
            if was_inactive:
                user.is_active = True
                db.session.commit()
            
            where = dict(name=user.username, nas=nas.shortname, ip=nas.nasname)
            message = (tr('Authentication successful! User {name} can connect to {nas} ({ip}). User has been activated.', **where)
                       if was_inactive else tr('Authentication successful! User {name} can connect to {nas} ({ip})', **where))
            
            if request.is_json:
                return jsonify({
                    'success': True,
                    'message': message,
                    'activated': was_inactive
                })
            flash(message, 'success')
            return redirect(url_for('edit_user', user_id=user_id))
        else:
            error_msg = tr('Authentication failed')
            if 'Access-Reject' in result.stdout:
                error_msg = tr('Authentication failed: Invalid credentials or user not found')
            elif result.stderr:
                error_msg = tr('Authentication failed: {error}', error=result.stderr[:100])
            
            if request.is_json:
                return jsonify({
                    'success': False,
                    'message': error_msg,
                    'details': result.stdout[:200] if result.stdout else ''
                }), 400
            flash(error_msg, 'danger')
            return redirect(url_for('edit_user', user_id=user_id))
            
    except subprocess.TimeoutExpired:
        error_msg = tr('Connection test timed out. NAS {nas} may be unreachable.', nas=nas.shortname)
        if request.is_json:
            return jsonify({
                'success': False,
                'message': error_msg
            }), 500
        flash(error_msg, 'danger')
        return redirect(url_for('edit_user', user_id=user_id))
    except FileNotFoundError:
        error_msg = tr('RADIUS test tool not available. Please test manually.')
        if request.is_json:
            return jsonify({
                'success': False,
                'message': error_msg,
                'manual_test': f'docker exec safenet-radius radtest {user.username} <password> {nas.nasname} 0 <NAS secret>'
            }), 500
        flash(error_msg, 'warning')
        return redirect(url_for('edit_user', user_id=user_id))
    except Exception as e:
        error_msg = tr('Test failed: {error}', error=str(e))
        if request.is_json:
            return jsonify({
                'success': False,
                'message': error_msg
            }), 500
        flash(error_msg, 'danger')
        return redirect(url_for('edit_user', user_id=user_id))


@app.route('/users/delete/<int:user_id>', methods=['POST'])
@login_required
def delete_user(user_id):
    _check_csrf()
    user = owned_or_404(RadUser, user_id)
    username = user.username
    disconnect_subscriber(user.tenant_id, username)
    
    # Delete all related records
    RadCheck.query.filter_by(username=username).delete()
    RadReply.query.filter_by(username=username).delete()
    RadUserGroup.query.filter_by(username=username).delete()
    db.session.delete(user)
    
    db.session.commit()
    flash(tr('User {name} deleted successfully.', name=username), 'success')
    return redirect(url_for('users'))


# Plan management routes
@app.route('/plans')
@login_required
@role_required('admin')
def plans():
    all_plans = scoped(Plan).order_by(Plan.created_at.desc()).all()
    return render_template('plans/list.html', plans=all_plans)


@app.route('/plans/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_plan():
    form = PlanForm()
    form.vendor.choices = Config.SUPPORTED_VENDORS
    
    if form.validate_on_submit():
        if scoped(Plan).filter_by(name=form.name.data).first():
            flash(tr('Plan name already exists.'), 'danger')
            return render_template('plans/form.html', form=form, title=tr('Add Plan'))
        
        plan = Plan(
            tenant_id=tenant_id(),
            group_name=_new_group_name(form.name.data),
            name=form.name.data,
            description=form.description.data,
            vendor=form.vendor.data,
            is_active=form.is_active.data,
            upload_speed=form.upload_speed.data if form.upload_speed.data else None,
            download_speed=form.download_speed.data if form.download_speed.data else None,
            data_cap=form.data_cap.data * 1073741824 if form.data_cap.data else None,  # Convert GB to bytes
            data_cap_period=form.data_cap_period.data if form.data_cap_period.data else 'monthly',
            last_reset=datetime.utcnow() if form.data_cap.data else None
        )
        db.session.add(plan)
        db.session.flush()
        _sync_plan_rate_limit(plan)
        db.session.commit()
        
        flash(tr('Plan {name} created successfully.', name=form.name.data), 'success')
        return redirect(url_for('edit_plan', plan_id=plan.id))
    
    return render_template('plans/form.html', form=form, title=tr('Add Plan'))


@app.route('/plans/edit/<int:plan_id>', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def edit_plan(plan_id):
    plan = owned_or_404(Plan, plan_id)
    form = PlanForm(obj=plan)
    form.vendor.choices = Config.SUPPORTED_VENDORS
    
    # Convert data_cap from bytes to GB for display
    if plan.data_cap:
        form.data_cap.data = int(plan.data_cap / 1073741824)
    if plan.data_cap_period:
        form.data_cap_period.data = plan.data_cap_period
    
    if form.validate_on_submit():
        clash = scoped(Plan).filter(Plan.name == form.name.data, Plan.id != plan.id).first()
        if clash:
            flash(tr('Plan name already exists.'), 'danger')
            return redirect(url_for('edit_plan', plan_id=plan.id))
        plan.name = form.name.data   # group_name stays fixed, so users keep their plan
        plan.description = form.description.data
        plan.vendor = form.vendor.data
        plan.is_active = form.is_active.data
        plan.upload_speed = form.upload_speed.data if form.upload_speed.data else None
        plan.download_speed = form.download_speed.data if form.download_speed.data else None
        if form.data_cap.data:
            plan.data_cap = form.data_cap.data * 1073741824  # Convert GB to bytes
            plan.data_cap_period = form.data_cap_period.data if form.data_cap_period.data else 'monthly'
            # Set last_reset if not already set
            if not plan.last_reset:
                plan.last_reset = datetime.utcnow()
        else:
            plan.data_cap = None
            plan.data_cap_period = None
        
        _sync_plan_rate_limit(plan)
        db.session.commit()
        flash(tr('Plan {name} updated successfully.', name=plan.name), 'success')
        return redirect(url_for('plans'))
    
    # Get attributes
    attributes = PlanAttribute.query.filter_by(plan_id=plan.id).order_by(PlanAttribute.priority).all()
    
    return render_template('plans/edit.html', form=form, plan=plan, attributes=attributes, title=tr('Edit Plan'))


@app.route('/plans/<int:plan_id>/attributes/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_plan_attribute(plan_id):
    plan = owned_or_404(Plan, plan_id)
    form = PlanAttributeForm()
    form.vendor.choices = [('', tr('-- Standard --'))] + Config.SUPPORTED_VENDORS
    
    if form.validate_on_submit():
        attribute = PlanAttribute(
            plan_id=plan.id,
            attribute=form.attribute.data,
            op=form.op.data,
            value=form.value.data,
            vendor=form.vendor.data if form.vendor.data else None,
            priority=form.priority.data
        )
        db.session.add(attribute)
        
        # Also add to radgroupreply
        groupreply = RadGroupReply(
            groupname=plan.group_name,
            attribute=form.attribute.data,
            op=form.op.data,
            value=form.value.data,
            priority=form.priority.data
        )
        db.session.add(groupreply)
        
        db.session.commit()
        flash(tr('Attribute added successfully.'), 'success')
        return redirect(url_for('edit_plan', plan_id=plan.id))
    
    return render_template('plans/attribute_form.html', form=form, plan=plan, title=tr('Add Attribute'))


@app.route('/plans/reset-data-cap/<int:plan_id>', methods=['POST'])
@login_required
@role_required('admin')
def reset_plan_data_cap(plan_id):
    """Reset data cap counter for all users in a plan"""
    _check_csrf()
    plan = owned_or_404(Plan, plan_id)
    plan.last_reset = datetime.utcnow()
    
    # Reset all users in this plan
    users = scoped(RadUser).filter_by(plan_id=plan_id).all()
    for user in users:
        if user.data_cap_period == plan.data_cap_period or not user.data_cap_period:
            user.last_reset = datetime.utcnow()
    
    db.session.commit()
    flash(tr('Data cap reset for plan {name} and all users in this plan. Counter will reset based on {period} period.',
             name=plan.name, period=tr(plan.data_cap_period or 'monthly')), 'success')
    return redirect(url_for('edit_plan', plan_id=plan_id))


@app.route('/users/<int:user_id>/reset-data-cap', methods=['POST'])
@login_required
@role_required('admin')
def reset_user_data_cap(user_id):
    """Start one customer's data cap counter again (the edit page offered this, but the route was missing)."""
    _check_csrf()
    user = owned_or_404(RadUser, user_id)
    user.last_reset = datetime.utcnow()
    db.session.commit()
    flash(tr('Data cap counter reset for {name}.', name=user.username), 'success')
    return redirect(url_for('edit_user', user_id=user.id))


@app.route('/plans/<int:plan_id>/attributes/<int:attr_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_plan_attribute(plan_id, attr_id):
    _check_csrf()
    plan = owned_or_404(Plan, plan_id)
    attribute = PlanAttribute.query.filter_by(id=attr_id, plan_id=plan.id).first_or_404()
    
    # Also delete from radgroupreply
    RadGroupReply.query.filter_by(
        groupname=plan.group_name,
        attribute=attribute.attribute
    ).delete()
    
    db.session.delete(attribute)
    db.session.commit()
    
    flash(tr('Attribute deleted successfully.'), 'success')
    return redirect(url_for('edit_plan', plan_id=plan_id))


@app.route('/plans/delete/<int:plan_id>', methods=['POST'])
@login_required
@role_required('admin')
def delete_plan(plan_id):
    _check_csrf()
    plan = owned_or_404(Plan, plan_id)
    plan_name = plan.name
    
    # Delete related records
    RadGroupCheck.query.filter_by(groupname=plan.group_name).delete()
    RadGroupReply.query.filter_by(groupname=plan.group_name).delete()
    RadUserGroup.query.filter_by(groupname=plan.group_name).delete()
    
    db.session.delete(plan)
    db.session.commit()
    
    flash(tr('Plan {name} deleted successfully.', name=plan_name), 'success')
    return redirect(url_for('plans'))


# NAS management routes
@app.route('/nas')
@login_required
@role_required('admin')
def nas_list():
    all_nas = scoped(Nas).order_by(Nas.created_at.desc()).all()
    return render_template('nas/list.html', nas_list=all_nas)


@app.route('/nas/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_nas():
    form = NasForm()
    form.vendor.choices = Config.SUPPORTED_VENDORS
    
    if form.validate_on_submit():
        # IPs are global: FreeRADIUS identifies a router by its address
        if Nas.query.filter_by(nasname=form.nasname.data).first():
            flash(tr('A router with this IP address is already registered.'), 'danger')
            return render_template('nas/form.html', form=form, title=tr('Add NAS'))
        
        nas = Nas(
            tenant_id=tenant_id(),
            site_id=site_for_new_things().id,
            nasname=form.nasname.data,
            shortname=form.shortname.data,
            type=form.type.data,
            secret=form.secret.data,
            vendor=form.vendor.data,
            ports=form.ports.data,
            server=form.server.data,
            community=form.community.data,
            description=form.description.data,
            is_active=form.is_active.data
        )
        db.session.add(nas)
        db.session.commit()
        
        flash(tr('NAS {name} added successfully.', name=form.shortname.data), 'success')
        return redirect(url_for('nas_list'))
    
    return render_template('nas/form.html', form=form, title=tr('Add NAS'))


@app.route('/nas/edit/<int:nas_id>', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def edit_nas(nas_id):
    nas = owned_or_404(Nas, nas_id)
    form = NasForm(obj=nas)
    form.vendor.choices = Config.SUPPORTED_VENDORS
    
    if form.validate_on_submit():
        if Nas.query.filter(Nas.nasname == form.nasname.data, Nas.id != nas.id).first():
            flash(tr('A router with this IP address is already registered.'), 'danger')
            return render_template('nas/form.html', form=form, nas=nas, title=tr('Edit NAS'))
        nas.nasname = form.nasname.data
        nas.shortname = form.shortname.data
        nas.type = form.type.data
        nas.secret = form.secret.data
        nas.vendor = form.vendor.data
        nas.ports = form.ports.data
        nas.server = form.server.data
        nas.community = form.community.data
        nas.description = form.description.data
        nas.is_active = form.is_active.data
        
        db.session.commit()
        flash(tr('NAS {name} updated successfully.', name=nas.shortname), 'success')
        return redirect(url_for('nas_list'))
    
    return render_template('nas/form.html', form=form, nas=nas, title=tr('Edit NAS'))


@app.route('/nas/test/<int:nas_id>', methods=['POST'])
@login_required
@role_required('admin')
def test_nas_connection(nas_id):
    """Test RADIUS connection to a NAS device"""
    _check_csrf()
    nas = owned_or_404(Nas, nas_id)
    
    try:
        # Test if NAS is reachable
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(3)
        
        # Try to connect to RADIUS port
        test_result = sock.connect_ex((nas.nasname, 1812))
        sock.close()
        
        if test_result == 0:
            message = tr('NAS {name} ({ip}) is reachable on port 1812', name=nas.shortname, ip=nas.nasname)
            if request.is_json:
                return jsonify({
                    'success': True,
                    'message': message
                })
            flash(message, 'success')
        else:
            message = tr('Cannot reach NAS {name} ({ip}) on port 1812. Check network connectivity.', name=nas.shortname, ip=nas.nasname)
            if request.is_json:
                return jsonify({
                    'success': False,
                    'message': message
                }), 400
            flash(message, 'warning')
    except socket.gaierror:
        message = tr('Invalid IP address: {ip}', ip=nas.nasname)
        if request.is_json:
            return jsonify({
                'success': False,
                'message': message
            }), 400
        flash(message, 'danger')
    except Exception as e:
        message = tr('Connection test failed: {error}', error=str(e))
        if request.is_json:
            return jsonify({
                'success': False,
                'message': message
            }), 500
        flash(message, 'danger')
    
    return redirect(url_for('nas_list'))


@app.route('/nas/delete/<int:nas_id>', methods=['POST'])
@login_required
@role_required('admin')
def delete_nas(nas_id):
    _check_csrf()
    nas = owned_or_404(Nas, nas_id)
    shortname = nas.shortname
    
    db.session.delete(nas)
    db.session.commit()
    
    flash(tr('NAS {name} deleted successfully.', name=shortname), 'success')
    return redirect(url_for('nas_list'))


# Accounting routes
@app.route('/accounting')
@login_required
def accounting():
    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '', type=str)
    status = request.args.get('status', 'all', type=str)
    
    query = _site_filters(tenant_id(), current_site())['sessions'](RadAcct.query)
    
    if search:
        query = query.filter(or_(
            RadAcct.username.like(f'%{search}%'),
            RadAcct.nasipaddress.like(f'%{search}%'),
            RadAcct.framedipaddress.like(f'%{search}%')
        ))
    
    if status == 'active':
        query = query.filter(RadAcct.acctstoptime.is_(None))
    elif status == 'closed':
        query = query.filter(RadAcct.acctstoptime.isnot(None))
    
    pagination = query.order_by(desc(RadAcct.acctstarttime)).paginate(
        page=page, per_page=Config.ITEMS_PER_PAGE, error_out=False
    )
    
    return render_template('accounting/list.html', pagination=pagination, search=search, status=status)


@app.route('/accounting/<int:session_id>')
@login_required
def accounting_detail(session_id):
    session = _site_filters(tenant_id(), current_site())['sessions'](RadAcct.query) \
        .filter(RadAcct.radacctid == session_id).first_or_404()
    
    # Calculate bandwidth usage
    total_bytes = (session.acctinputoctets or 0) + (session.acctoutputoctets or 0)
    total_mb = total_bytes / 1048576
    total_gb = total_bytes / 1073741824
    
    # Calculate session duration
    if session.acctstoptime:
        duration = session.acctstoptime - session.acctstarttime
        duration_seconds = duration.total_seconds()
    elif session.acctupdatetime:
        duration = session.acctupdatetime - session.acctstarttime
        duration_seconds = duration.total_seconds()
    else:
        duration_seconds = 0
    
    return render_template('accounting/detail.html', 
                         session=session, 
                         total_bytes=total_bytes,
                         total_mb=total_mb,
                         total_gb=total_gb,
                         duration_seconds=duration_seconds)


# Authentication/Authorization logs
@app.route('/auth-logs')
@login_required
def auth_logs():
    """View authentication and authorization logs"""
    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '', type=str)
    reply_filter = request.args.get('reply', 'all', type=str)
    
    mine = RadPostAuth.username.in_(tenant_usernames())
    query = RadPostAuth.query.filter(mine)
    
    if search:
        query = query.filter(RadPostAuth.username.like(f'%{search}%'))
    
    if reply_filter == 'Access-Accept':
        query = query.filter(RadPostAuth.reply == 'Access-Accept')
    elif reply_filter == 'Access-Reject':
        query = query.filter(RadPostAuth.reply == 'Access-Reject')
    elif reply_filter == 'Access-Challenge':
        query = query.filter(RadPostAuth.reply == 'Access-Challenge')
    
    pagination = query.order_by(desc(RadPostAuth.authdate)).paginate(
        page=page, per_page=Config.ITEMS_PER_PAGE, error_out=False
    )
    
    # Statistics
    total_auths = RadPostAuth.query.filter(mine).count()
    accepted = RadPostAuth.query.filter(mine, RadPostAuth.reply == 'Access-Accept').count()
    rejected = RadPostAuth.query.filter(mine, RadPostAuth.reply == 'Access-Reject').count()
    challenged = RadPostAuth.query.filter(mine, RadPostAuth.reply == 'Access-Challenge').count()
    
    return render_template('auth/logs.html', 
                         pagination=pagination, 
                         search=search,
                         reply_filter=reply_filter,
                         total_auths=total_auths,
                         accepted=accepted,
                         rejected=rejected,
                         challenged=challenged)


# RADIUS Features Configuration
@app.route('/radius-features')
@login_required
def radius_features():
    """Display all available RADIUS features and attributes"""
    
    # Standard RADIUS attributes
    standard_attributes = {
        'Session Management': [
            ('Session-Timeout', ':=', '3600', 'Maximum session time in seconds'),
            ('Idle-Timeout', ':=', '600', 'Disconnect after idle time (seconds)'),
            ('Acct-Interim-Interval', ':=', '300', 'Accounting update interval (seconds)'),
            ('Max-Daily-Session', ':=', '28800', 'Maximum daily session time (seconds)'),
        ],
        'Network Configuration': [
            ('Framed-IP-Address', ':=', '192.168.1.100', 'Assign specific IP address'),
            ('Framed-IP-Netmask', ':=', '255.255.255.0', 'Subnet mask for framed IP'),
            ('Framed-Route', ':=', '192.168.2.0/24', 'Add static route'),
            ('Framed-IPX-Network', ':=', '0x12345678', 'IPX network number'),
        ],
        'Service Control': [
            ('Service-Type', ':=', 'Framed-User', 'Type of service (Framed-User, Login-User, etc.)'),
            ('Framed-Protocol', ':=', 'PPP', 'Framing protocol (PPP, SLIP, etc.)'),
            ('Reply-Message', ':=', 'Welcome!', 'Message to user'),
            ('Login-Service', ':=', 'Telnet', 'Login service type'),
        ],
        'Bandwidth & QoS': [
            ('Mikrotik-Rate-Limit', ':=', '10M/10M', 'MikroTik: Upload/Download speed limit'),
            ('Cisco-AVPair', ':=', 'ip:sub-qos-policy-in=POLICY_10M', 'Cisco: QoS policy'),
            ('WISPr-Bandwidth-Max-Down', ':=', '10485760', 'Maximum download bandwidth (bytes/sec)'),
            ('WISPr-Bandwidth-Max-Up', ':=', '10485760', 'Maximum upload bandwidth (bytes/sec)'),
        ],
        'VLAN Assignment': [
            ('Tunnel-Type', ':=', 'VLAN', 'Tunnel type (VLAN, etc.)'),
            ('Tunnel-Medium-Type', ':=', 'IEEE-802', 'Tunnel medium type'),
            ('Tunnel-Private-Group-Id', ':=', '100', 'VLAN ID'),
        ],
        'Data Limits': [
            ('Mikrotik-Recv-Limit', ':=', '10737418240', 'MikroTik: Receive limit in bytes'),
            ('Mikrotik-Xmit-Limit', ':=', '10737418240', 'MikroTik: Transmit limit in bytes'),
            ('Ubiquiti-Data-Limit-Down', ':=', '10737418240', 'Ubiquiti: Download limit in bytes'),
            ('Ubiquiti-Data-Limit-Up', ':=', '10737418240', 'Ubiquiti: Upload limit in bytes'),
        ],
    }
    
    # Vendor-specific attributes
    vendor_attributes = {
        'Cisco': [
            ('Cisco-AVPair', ':=', 'ip:inacl#1=permit ip any any', 'Input ACL'),
            ('Cisco-AVPair', ':=', 'ip:outacl#1=permit ip any any', 'Output ACL'),
            ('Cisco-AVPair', ':=', 'ip:sub-qos-policy-in=POLICY_10M', 'Input QoS policy'),
            ('Cisco-AVPair', ':=', 'ip:sub-qos-policy-out=POLICY_10M', 'Output QoS policy'),
        ],
        'MikroTik': [
            ('Mikrotik-Rate-Limit', ':=', '10M/10M', 'Upload/Download speed'),
            ('Mikrotik-Recv-Limit', ':=', '10737418240', 'Receive data limit (bytes)'),
            ('Mikrotik-Xmit-Limit', ':=', '10737418240', 'Transmit data limit (bytes)'),
            ('Mikrotik-Address-List', ':=', 'premium_users', 'Address list assignment'),
        ],
        'Ubiquiti/UniFi': [
            ('Ubiquiti-Data-Limit-Down', ':=', '10737418240', 'Download limit (bytes)'),
            ('Ubiquiti-Data-Limit-Up', ':=', '10737418240', 'Upload limit (bytes)'),
            ('Ubiquiti-VLAN-ID', ':=', '100', 'VLAN assignment'),
        ],
        'Aruba': [
            ('Aruba-User-Role', ':=', 'employee', 'User role assignment'),
            ('Aruba-Admin-Role', ':=', 'network-admin', 'Admin role assignment'),
        ],
    }
    
    return render_template('radius/features.html',
                         standard_attributes=standard_attributes,
                         vendor_attributes=vendor_attributes)


# Vouchers
VOUCHER_CODE_LENGTH = 8


def _check_csrf():
    if g.get('csrf_valid'):            # the mobile app's API: signed in by token, no cookie to misuse (mobile_more._web)
        return
    try:
        validate_csrf(request.form.get('csrf_token') or request.headers.get('X-CSRFToken'))
    except ValidationError:
        abort(400)


def _new_voucher_code(taken):
    """Random numeric code (digits only: no case or O/0 confusion on phones)."""
    while True:
        code = ''.join(secrets.choice('0123456789') for _ in range(VOUCHER_CODE_LENGTH))
        if code[0] != '0' and code not in taken:
            taken.add(code)
            return code


def disconnect_subscriber(tid, username):
    """Cut a user/voucher off right away. SafeNet gateways pick up the kick on
    their next check (about 10 s); routers in the nas table get a RADIUS
    Disconnect-Request for each open session. Caller commits."""
    db.session.add(SessionKick(tenant_id=tid, username=username))
    recent = datetime.utcnow() - timedelta(days=2)
    targets = []
    for s in RadAcct.query.filter(RadAcct.username == username, RadAcct.acctstoptime.is_(None),
                                  func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime) >= recent):
        nas = Nas.query.filter_by(nasname=s.nasipaddress, tenant_id=tid).first()
        if nas and nas.secret:
            targets.append((s.nasipaddress, nas.secret, username, s.acctsessionid, s.framedipaddress))

    for s in RadAcct.query.filter(RadAcct.username == username, RadAcct.acctstoptime.is_(None),
                                  RadAcct.calledstationid.like('omada-%'),
                                  func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime) >= recent):
        site = db.session.get(Site, int(s.calledstationid.split('-', 1)[1])) if s.calledstationid[6:].isdigit() else None
        if site is not None and site.tenant_id == tid:
            _omada_unauth_async(site, s.callingstationid)
            s.acctstoptime, s.acctterminatecause = datetime.utcnow(), 'Admin-Reset'

    for s in RadAcct.query.filter(RadAcct.username == username, RadAcct.acctstoptime.is_(None),
                                  RadAcct.calledstationid.like('unifi-%'),
                                  func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime) >= recent):
        site = db.session.get(Site, int(s.calledstationid[6:])) if s.calledstationid[6:].isdigit() else None
        if site is not None and site.tenant_id == tid:
            _unifi_unauth_async(site, s.callingstationid)
            s.acctstoptime, s.acctterminatecause = datetime.utcnow(), 'Admin-Reset'

    def send():
        for target in targets:
            ok, message = radclient.disconnect(*target)
            log.info('disconnect %s on %s: %s', username, target[0], message)
    if targets:
        threading.Thread(target=send, daemon=True).start()
    return len(targets)


def _radius_username_taken(username):
    """RADIUS usernames are global: users, voucher codes and radcheck rows of every tenant."""
    return bool(RadUser.query.filter_by(username=username).first()
                or Voucher.query.filter_by(code=username).first()
                or RadCheck.query.filter_by(username=username).first())


def _sync_plan_rate_limit(plan):
    """Keep Mikrotik-Rate-Limit ("upload/download") in step with the plan's speeds,
    unless the plan has its own Mikrotik-Rate-Limit attribute."""
    if PlanAttribute.query.filter_by(plan_id=plan.id, attribute='Mikrotik-Rate-Limit').first():
        return
    RadGroupReply.query.filter_by(groupname=plan.group_name, attribute='Mikrotik-Rate-Limit').delete()
    if plan.upload_speed or plan.download_speed:
        db.session.add(RadGroupReply(groupname=plan.group_name, attribute='Mikrotik-Rate-Limit', op=':=',
                                     value=f'{plan.upload_speed or 0}/{plan.download_speed or 0}'))


def _new_group_name(plan_name):
    """Globally unique FreeRADIUS group for a new plan of the current tenant."""
    base = f't{tenant_id()}-{plan_name}'[:56]
    name = base
    while Plan.query.filter_by(group_name=name).first():
        name = f'{base}-{secrets.token_hex(3)}'
    return name


def _create_vouchers(count, plan, minutes, price, batch, tenant=None, max_devices=1, is_free=False, site_id=None, sites=None):
    """Adds `count` vouchers (and their RADIUS rows) to the session; caller commits. `sites`: the only sites they
    work at (none: all); the first Reyee one among them (else the first) is their home site."""
    if sites:
        site_id = next((x for x in sites if x.ruijie_ready), sites[0]).id
    elif sites is not None and tenant is None:      # every site (made in the dashboard): Ruijie's login page needs
        here = db.session.get(Site, site_id) if site_id else None     # the code on Ruijie Cloud, so a Reyee site is home
        if here is None or not here.ruijie_ready:
            reyee = next((x for x in tenant_sites() if x.ruijie_ready), None)
            site_id = reyee.id if reyee else site_id
    # Codes double as RADIUS usernames, so avoid clashes with both tables.
    taken = {c for (c,) in db.session.query(Voucher.code)}
    taken |= {u for (u,) in db.session.query(RadCheck.username).distinct()}
    site = db.session.get(Site, site_id) if site_id else None
    ruijie_state = 'pending' if site is not None and site.ruijie_ready else None    # also made on Ruijie Cloud
    created = []
    for _ in range(count):
        code = _new_voucher_code(taken)
        voucher = Voucher(tenant_id=tenant if tenant is not None else tenant_id(),
                          code=code, plan_id=plan.id if plan else None, batch=batch,
                          validity_minutes=minutes, price=None if is_free else price,
                          max_devices=max_devices or 1, is_free=bool(is_free), site_id=site_id, ruijie_state=ruijie_state)
        if sites:
            voucher.sites = list(sites)
        db.session.add(voucher)
        db.session.add(RadCheck(username=code, attribute='Cleartext-Password', op=':=', value=code))
        if plan:
            db.session.add(RadUserGroup(username=code, groupname=plan.group_name, priority=1))
        created.append(voucher)
    return created


def _voucher_query(batch='', state='', search=''):
    """The vouchers the list shows for these filters (this business, the selected site)."""
    now = datetime.utcnow()
    query = _site_filters(tenant_id(), current_site())['vouchers'](scoped(Voucher))
    if batch:
        query = query.filter(Voucher.batch == batch)
    if search:
        query = query.filter(Voucher.code.like(f'%{search}%'))
    if state == 'unused':
        query = query.filter(Voucher.status == 'unused')
    elif state == 'active':
        query = query.filter(Voucher.status == 'active', Voucher.expires_at > now)
    elif state == 'expired':
        query = query.filter(Voucher.status != 'disabled', Voucher.expires_at <= now)
    elif state == 'disabled':
        query = query.filter(Voucher.status == 'disabled')
    return query


@app.route('/vouchers')
@login_required
def vouchers():
    page = request.args.get('page', 1, type=int)
    batch = request.args.get('batch', '', type=str)
    state = request.args.get('state', '', type=str)
    search = request.args.get('search', '', type=str).strip()

    now = datetime.utcnow()
    query = _voucher_query(batch, state, search)

    pagination = query.order_by(Voucher.created_at.desc(), Voucher.id.desc()).paginate(
        page=page, per_page=Config.ITEMS_PER_PAGE, error_out=False
    )

    batches = [b for (b,) in db.session.query(Voucher.batch).filter(Voucher.tenant_id == tenant_id())
               .group_by(Voucher.batch).order_by(func.max(Voucher.created_at).desc()).limit(50)]
    stats = {
        'unused': scoped(Voucher).filter_by(status='unused').count(),
        'active': scoped(Voucher).filter(Voucher.status == 'active', Voucher.expires_at > now).count(),
        'expired': scoped(Voucher).filter(Voucher.status != 'disabled', Voucher.expires_at <= now).count(),
        'sold_value': db.session.query(func.coalesce(func.sum(Voucher.price), 0))
                        .filter(Voucher.tenant_id == tenant_id(), Voucher.first_used_at.isnot(None)).scalar(),
    }
    stats.update(_free_trial_stats(tenant_id()))
    return render_template('vouchers/list.html', pagination=pagination, batches=batches,
                           batch=batch, state=state, search=search, stats=stats,
                           currency=current_tenant().currency)


def _mac_key(mac):
    return (mac or '').strip().lower().replace('-', ':')[:17] or None


def _returning_code(tid, mac, site=None):
    """The voucher a phone already paid for and can still use (time left, not disabled) at this site, so a guest
    who reconnects is let back in without typing the code again. None if there is none."""
    raw = re.sub(r'[^0-9A-Fa-f]', '', mac or '').upper()
    if len(raw) != 12:
        return None
    dashed = '-'.join(raw[i:i + 2] for i in range(0, 12, 2))
    now = datetime.utcnow() + timedelta(seconds=60)
    candidates = [c for (c,) in db.session.query(Voucher.code).filter(Voucher.tenant_id == tid, Voucher.first_mac == dashed.lower().replace('-', ':'),
                                                                     Voucher.status == 'active', Voucher.expires_at > now)
                  .order_by(Voucher.expires_at.desc()).limit(5)]
    forms = (dashed, dashed.replace('-', ':'))               # MikroTik writes the address with colons
    used = db.session.query(RadAcct.username).filter(RadAcct.callingstationid.in_(forms)) \
        .order_by(RadAcct.acctstarttime.desc()).limit(20).all()
    names = [u for (u,) in used if u not in candidates]
    if names:
        candidates += [c for (c,) in db.session.query(Voucher.code).filter(Voucher.tenant_id == tid, Voucher.code.in_(names),
                                                                          Voucher.status == 'active', Voucher.expires_at > now)
                       .order_by(Voucher.expires_at.desc())]
    if site is not None and candidates:
        allowed = {v.code for v in Voucher.query.filter(Voucher.tenant_id == tid, Voucher.code.in_(candidates)) if v.works_at(site)}
        candidates = [c for c in candidates if c in allowed]
    for code in candidates:
        # not if an admin disconnected it after this phone last logged in with it
        last = db.session.query(func.max(RadAcct.acctstarttime)).filter(RadAcct.username == code,
                                                                          RadAcct.callingstationid.in_(forms)).scalar()
        kicked = SessionKick.query.filter(SessionKick.tenant_id == tid, SessionKick.username == code,
                                          *([SessionKick.created_at >= last] if last else [])).first()
        if not kicked:
            return code
    # a package bought in the guest app for this phone, not started yet: it starts now
    waiting = [v for v in Voucher.query.filter(
        Voucher.tenant_id == tid, Voucher.first_mac == dashed.lower().replace('-', ':'), Voucher.first_used_at.is_(None),
        Voucher.status == 'unused', Voucher.is_free.is_(False)).order_by(Voucher.id).limit(5) if v.works_at(site)]
    return waiting[0].code if waiting else None


def _free_trial_stats(tid):
    """How many phones used a free trial, and how many of them paid for a package afterwards."""
    tried = dict(db.session.query(Voucher.first_mac, func.min(Voucher.first_used_at))
                 .filter(Voucher.tenant_id == tid, Voucher.is_free.is_(True), Voucher.first_mac.isnot(None))
                 .group_by(Voucher.first_mac))
    bought = set()
    if tried:
        for mac, paid_at in (db.session.query(Payment.client_mac, Payment.created_at)
                             .filter(Payment.tenant_id == tid, Payment.status == 'paid', Payment.client_mac.isnot(None))):
            key = _mac_key(mac)
            if key in tried and paid_at >= tried[key]:
                bought.add(key)
    return {'free_used': len(tried), 'free_bought': len(bought)}


@app.route('/vouchers/<int:voucher_id>')
@login_required
def voucher_detail(voucher_id):
    """Everything about one code: its state and times, who paid for it, its sessions and its login attempts."""
    v = _voucher_query().filter(Voucher.id == voucher_id).first_or_404()
    payments = scoped(Payment).filter(Payment.voucher_id == v.id).order_by(Payment.created_at.desc()).all()
    sessions = _site_filters(tenant_id(), current_site())['sessions'](RadAcct.query).filter(RadAcct.username == v.code) \
        .order_by(RadAcct.acctstarttime.desc()).limit(25).all()
    attempts = RadPostAuth.query.filter(RadPostAuth.username == v.code).order_by(desc(RadPostAuth.authdate)).limit(15).all()
    phones = {n for p in payments for n in (_normalize_tz_phone(p.phone or ''), _normalize_tz_phone(p.gift_phone or '')) if n}
    contacts = {c.phone: c for c in SmsContact.query.filter(SmsContact.tenant_id == tenant_id(), SmsContact.phone.in_(list(phones) or ['-']))}
    can_print = _printable_vouchers().filter(Voucher.id == v.id).count() > 0
    return render_template('vouchers/detail.html', v=v, can_print=can_print, payments=payments, sessions=sessions, attempts=attempts, contacts=contacts,
                           currency=current_tenant().currency, offset=_local_offset(), now=datetime.utcnow())


@app.route('/open/<path:name>')
@login_required
def open_login(name):
    """A code or login name shown on a page (sessions, live, logs): its voucher page, or the customer account."""
    name = name.strip()[:64]
    v = _voucher_query().filter(Voucher.code == name).first()
    if v:
        return redirect(url_for('voucher_detail', voucher_id=v.id))
    user = scoped(RadUser).filter(RadUser.username == name).first()
    if user:
        return redirect(url_for('edit_user', user_id=user.id))
    return redirect(url_for('vouchers', search=name))


@app.route('/vouchers/generate', methods=['GET', 'POST'])
@login_required
def generate_vouchers():
    form = VoucherGenerateForm()
    form.plan_id.choices = [(0, tr('-- No Plan --'))] + [(p.id, p.name) for p in scoped(Plan).filter_by(is_active=True).all()]

    if form.validate_on_submit():
        plan = scoped(Plan).filter_by(id=form.plan_id.data).first() if form.plan_id.data else None
        minutes = form.validity_value.data * (1440 if form.validity_unit.data == 'days' else 60)
        price = Decimal(form.price.data.strip()) if form.price.data and not form.is_free.data else None
        batch = (form.batch.data or '').strip() or \
            ('Free trial ' if form.is_free.data else '') + datetime.utcnow().strftime('%Y%m%d-%H%M%S')

        sites = _picked_sites()
        if sites is False:
            flash(tr('Choose at least one site, or All sites.'), 'danger')
            return render_template('vouchers/generate.html', form=form, currency=current_tenant().currency,
                                   sites=tenant_sites(), picked=[])
        made = _create_vouchers(form.count.data, plan, minutes, price, batch, max_devices=form.max_devices.data,
                                is_free=form.is_free.data, site_id=site_for_new_things().id, sites=sites)
        db.session.commit()
        _ruijie_push_now(made)

        flash(tr('{n} vouchers created in batch "{batch}".', n=form.count.data, batch=batch), 'success')
        return redirect(url_for('vouchers', batch=batch))

    return render_template('vouchers/generate.html', form=form, currency=current_tenant().currency, sites=tenant_sites(),
                           picked=None)


def _picked_sites():
    """The sites ticked on a voucher form: [] for all sites, False if none was ticked."""
    if request.form.get('sites_all') or not request.form.get('sites_form') or len(tenant_sites()) < 2:
        return []
    ids = {int(x) for x in request.form.getlist('sites') if x.isdigit()}
    sites = [x for x in tenant_sites() if x.id in ids]
    return sites or False


VOUCHER_EDIT_FIELDS = ('plan', 'validity', 'price', 'devices', 'sites')


def _vouchers_to_edit():
    """The vouchers an edit is for: ?ids=1,2 (or ids fields), or every voucher matching the list's filters."""
    src = request.form if request.method == 'POST' else request.args
    if src.get('scope') == 'all':
        return _voucher_query(src.get('batch', ''), src.get('state', ''), src.get('search', '').strip()).all()
    ids = [int(x) for x in ','.join(src.getlist('ids')).split(',') if x.strip().isdigit()]
    return _voucher_query().filter(Voucher.id.in_(ids)).order_by(Voucher.id).all() if ids else []


@app.route('/vouchers/edit', methods=['GET', 'POST'])
@login_required
def edit_vouchers():
    """Change a voucher's plan (speed), validity, price, devices and sites, or those of many vouchers at once."""
    if current_user.is_viewer:
        flash(tr("You don't have permission to open that page."), 'warning')
        return redirect(url_for('vouchers'))
    items = _vouchers_to_edit()
    if not items:
        flash(tr('No vouchers selected.'), 'warning')
        return redirect(url_for('vouchers'))
    plans = scoped(Plan).filter_by(is_active=True).order_by(Plan.name).all()
    one = items[0] if len(items) == 1 else None
    src = request.form if request.method == 'POST' else request.args
    keep = {k: src.get(k, '') for k in ('scope', 'batch', 'state', 'search')}
    keep['ids'] = ','.join(str(v.id) for v in items) if keep['scope'] != 'all' else ''
    if request.method == 'POST':
        _check_csrf()
        change = {f for f in VOUCHER_EDIT_FIELDS if one or request.form.get('change_' + f)}
        problem, plan, minutes, price, devices, sites = None, None, None, None, None, None
        if 'plan' in change:
            pid = request.form.get('plan_id', type=int) or 0
            plan = scoped(Plan).filter_by(id=pid).first() if pid else None
            if pid and plan is None:
                problem = tr('Choose a plan.')
        if 'validity' in change:
            value = request.form.get('validity_value', type=int) or 0
            minutes = value * (1440 if request.form.get('validity_unit') == 'days' else 60)
            if not 60 <= minutes <= 366 * 1440:
                problem = tr('Choose a validity between 1 hour and 366 days.')
        if 'price' in change:
            raw = (request.form.get('price') or '').replace(',', '').strip()
            if raw and not re.fullmatch(r'\d{1,9}(\.\d{1,2})?', raw):
                problem = tr('Enter the price as a number, e.g. 1000.')
            price = Decimal(raw) if raw else None
        if 'devices' in change:
            devices = request.form.get('max_devices', type=int) or 0
            if not 1 <= devices <= 10:
                problem = tr('Choose between 1 and 10 devices.')
        if 'sites' in change:
            sites = _picked_sites()
            if sites is False:
                problem = tr('Choose at least one site, or All sites.')
        if not change:
            problem = tr('Tick what you want to change.')
        if problem:
            flash(problem, 'danger')
            return redirect(url_for('edit_vouchers', **{k: v for k, v in keep.items() if v}))
        now = datetime.utcnow()
        for v in items:
            if 'plan' in change and v.plan_id != (plan.id if plan else None):
                v.plan_id = plan.id if plan else None
                RadUserGroup.query.filter_by(username=v.code).delete()
                if plan:
                    db.session.add(RadUserGroup(username=v.code, groupname=plan.group_name, priority=1))
            if 'validity' in change:
                v.validity_minutes = minutes
                if v.first_used_at:                       # already started: the end moves with it
                    v.expires_at = v.first_used_at + timedelta(minutes=minutes)
                    if v.expires_at <= now and v.status == 'active':
                        disconnect_subscriber(v.tenant_id, v.code)
            if 'price' in change and not v.is_free:
                v.price = price
            if 'devices' in change:
                v.max_devices = devices
            if 'sites' in change:
                v.sites = list(sites)
                if sites and not any(x.id == v.site_id for x in sites):
                    v.site_id = next((x for x in sites if x.ruijie_ready), sites[0]).id
        db.session.commit()
        flash(tr('{n} vouchers updated. Speed and time changes apply the next time a phone connects.', n=len(items)), 'success')
        return redirect(url_for('vouchers', batch=keep['batch'] or None, state=keep['state'] or None, search=keep['search'] or None))
    first = one or items[0]
    days = first.validity_minutes % 1440 == 0
    return render_template('vouchers/edit.html', items=items, one=one, plans=plans, sites=tenant_sites(), keep=keep,
                           currency=current_tenant().currency, validity_value=first.validity_minutes // (1440 if days else 60),
                           validity_unit='days' if days else 'hours', picked=[x.id for x in first.sites],
                           ruijie=any(v.ruijie_state for v in items))


PRINT_MOST = 2000                # voucher cards in one go (84 pages)


def _printable_vouchers(base=None):
    """Unused codes that can be printed to sell or give out: not the ones a customer already has (bought online, or
    made up to them after an outage, or a free trial started on their phone)."""
    base = scoped(Voucher) if base is None else base
    taken = db.session.query(Payment.voucher_id).filter(Payment.tenant_id == tenant_id(), Payment.voucher_id.isnot(None))
    gifts = db.session.query(OutageCredit.gift_voucher_id).filter(OutageCredit.gift_voucher_id.isnot(None))
    return base.filter(Voucher.status == 'unused', or_(Voucher.batch.is_(None), Voucher.batch.notin_(('online-payments', GUEST_TRIAL_BATCH))),
                       Voucher.id.notin_(taken), Voucher.id.notin_(gifts))


def _code_is_final():
    """Not waiting for Ruijie Cloud, which may still change the code ('catchup' codes never change)."""
    return or_(Voucher.ruijie_state.is_(None), Voucher.ruijie_state.notin_(('pending', 'sending')))


def _vouchers_to_print():
    """What ?ids=1,2 or ?batch= or ?search= asks to print (nothing: every unused code of the selected site).
    Returns (vouchers, how many are still being made on Ruijie Cloud, how many were left out over PRINT_MOST)."""
    batch, search = request.args.get('batch', ''), request.args.get('search', '').strip()
    ids = [int(x) for x in request.args.get('ids', '').split(',') if x.strip().isdigit()][:PRINT_MOST]
    # a chosen batch or code prints whatever site is selected, unless the account may only see one site
    anywhere = (ids or batch) and not current_user.site_id
    q = _printable_vouchers(scoped(Voucher) if anywhere else _voucher_query())
    if ids:
        q = q.filter(Voucher.id.in_(ids))
    if batch:
        q = q.filter(Voucher.batch == batch)
    if search:
        q = q.filter(Voucher.code.like(f'%{search}%'))
    waiting = q.filter(Voucher.ruijie_state.in_(('pending', 'sending'))).count()
    if waiting:
        _ruijie_push_soon()
    ready = q.filter(_code_is_final())
    items = ready.order_by(Voucher.id).limit(PRINT_MOST).all()
    return items, waiting, max(ready.count() - len(items), 0) if len(items) == PRINT_MOST else 0


def _print_batches():
    """[(batch, how many unused codes can be printed)], the newest batch first, for the selected site."""
    rows = _printable_vouchers(_voucher_query()).filter(_code_is_final()).with_entities(Voucher.batch, func.count(Voucher.id)) \
        .group_by(Voucher.batch).order_by(func.max(Voucher.created_at).desc()).all()
    return [(b, int(n)) for b, n in rows if b]


@app.route('/vouchers/print')
@login_required
def print_vouchers():
    """Cards of unused codes, any time after they were made: all of them, one batch, or the ones ticked in the list."""
    items, waiting, more = _vouchers_to_print()
    if waiting:
        flash(tr('{n} codes are still being made on Ruijie Cloud and are not shown. Refresh in a minute.', n=waiting), 'warning')
    if more:
        flash(tr('Only the first {n} are shown. Print one batch at a time for the rest.', n=f'{PRINT_MOST:,}'), 'warning')
    chosen = {k: v for k, v in (('batch', request.args.get('batch')), ('ids', request.args.get('ids')), ('search', request.args.get('search'))) if v}
    return render_template('vouchers/print.html', vouchers=items, batch=request.args.get('batch', ''), chosen=chosen,
                           batches=_print_batches(), hotspot=_hotspot_settings(current_tenant()))


def _voucher_pdf_response():
    """The same cards as a PDF (web page and mobile app)."""
    import voucher_pdf
    items = _vouchers_to_print()[0]
    batch = request.args.get('batch', '')
    name = re.sub(r'[^\w-]+', '-', f"vouchers {batch or (datetime.utcnow() + _local_offset()).strftime('%Y-%m-%d')}", flags=re.A).strip('-').lower()
    disposition = 'inline' if request.args.get('view') else 'attachment'
    return Response(voucher_pdf.build(items, _hotspot_settings(current_tenant()), tr, title=batch), mimetype='application/pdf',
                    headers={'Content-Disposition': f'{disposition}; filename={name}.pdf'})


@app.route('/vouchers/print.pdf')
@login_required
def print_vouchers_pdf():
    if not _vouchers_to_print()[0]:
        flash(tr('There are no unused vouchers to print.'), 'warning')
        return redirect(url_for('vouchers'))
    return _voucher_pdf_response()


@app.route('/vouchers/<int:voucher_id>/toggle', methods=['POST'])
@login_required
def toggle_voucher(voucher_id):
    _check_csrf()
    voucher = owned_or_404(Voucher, voucher_id)
    if voucher.status == 'disabled':
        voucher.status = 'active' if voucher.first_used_at else 'unused'
        voucher.disabled_reason = None
        flash(tr('Voucher {code} enabled.', code=voucher.code), 'success')
    else:
        voucher.status = 'disabled'
        disconnect_subscriber(voucher.tenant_id, voucher.code)
        flash(tr('Voucher {code} disabled and its devices disconnected.', code=voucher.code), 'success')
    db.session.commit()
    return redirect(request.referrer or url_for('vouchers'))


@app.route('/vouchers/<int:voucher_id>/delete', methods=['POST'])
@login_required
def delete_voucher(voucher_id):
    _check_csrf()
    voucher = owned_or_404(Voucher, voucher_id)
    code = voucher.code
    if voucher.first_used_at:
        disconnect_subscriber(voucher.tenant_id, code)
    RadCheck.query.filter_by(username=code).delete()
    RadReply.query.filter_by(username=code).delete()
    RadUserGroup.query.filter_by(username=code).delete()
    db.session.delete(voucher)
    db.session.commit()
    flash(tr('Voucher {code} deleted.', code=code), 'success')
    return redirect(request.referrer or url_for('vouchers'))


@app.route('/vouchers/bulk', methods=['POST'])
@login_required
def bulk_vouchers():
    """Disable, enable or delete the ticked vouchers, or every voucher matching the list's filters."""
    _check_csrf()
    batch, state, search = request.form.get('batch', ''), request.form.get('state', ''), request.form.get('search', '').strip()
    back = redirect(url_for('vouchers', batch=batch or None, state=state or None, search=search or None))
    action = request.form.get('action')
    if action == 'edit':
        if request.form.get('scope') == 'all':
            return redirect(url_for('edit_vouchers', scope='all', batch=batch or None, state=state or None, search=search or None))
        ids = ','.join(x for x in request.form.getlist('ids') if x.isdigit())
        return redirect(url_for('edit_vouchers', ids=ids) if ids else back)
    if action == 'print':                     # the unused ones among them
        if request.form.get('scope') == 'all':
            return redirect(url_for('print_vouchers', batch=batch or None, search=search or None))
        ids = ','.join(x for x in request.form.getlist('ids') if x.isdigit())
        return redirect(url_for('print_vouchers', ids=ids) if ids else back)
    if action not in ('disable', 'enable', 'delete'):
        flash(tr('Choose what to do with the vouchers.'), 'warning')
        return back
    if request.form.get('scope') == 'all':
        items = _voucher_query(batch, state, search).all()
    else:
        ids = [int(x) for x in request.form.getlist('ids') if x.isdigit()]
        items = _voucher_query().filter(Voucher.id.in_(ids)).all() if ids else []
    if not items:
        flash(tr('No vouchers selected.'), 'warning')
        return back
    now = datetime.utcnow()
    in_use = lambda v: v.status == 'active' and v.expires_at and v.expires_at > now
    changed = 0
    if action == 'disable':
        for v in items:
            if v.status != 'disabled':
                if in_use(v):
                    disconnect_subscriber(v.tenant_id, v.code)
                v.status = 'disabled'
                changed += 1
        db.session.commit()
        flash(tr('{n} vouchers disabled (phones using them were disconnected).', n=changed), 'success')
    elif action == 'enable':
        for v in items:
            if v.status == 'disabled':
                v.status, v.disabled_reason = ('active' if v.first_used_at else 'unused'), None
                changed += 1
        db.session.commit()
        flash(tr('{n} vouchers enabled.', n=changed), 'success')
    else:
        for v in items:
            if in_use(v):
                disconnect_subscriber(v.tenant_id, v.code)
        codes = [v.code for v in items]
        for chunk in range(0, len(codes), 500):
            part = codes[chunk:chunk + 500]
            RadCheck.query.filter(RadCheck.username.in_(part)).delete(synchronize_session=False)
            RadReply.query.filter(RadReply.username.in_(part)).delete(synchronize_session=False)
            RadUserGroup.query.filter(RadUserGroup.username.in_(part)).delete(synchronize_session=False)
        ids = [v.id for v in items]
        for chunk in range(0, len(ids), 500):
            Voucher.query.filter(Voucher.id.in_(ids[chunk:chunk + 500])).delete(synchronize_session=False)
        db.session.commit()
        flash(tr('{n} vouchers deleted.', n=len(codes)), 'success')
    return back


@app.route('/vouchers/delete-unused', methods=['POST'])
@login_required
def delete_unused_batch():
    _check_csrf()
    batch = request.form.get('batch', '')
    codes = [c for (c,) in db.session.query(Voucher.code).filter_by(tenant_id=tenant_id(), batch=batch, status='unused')]
    if codes:
        RadCheck.query.filter(RadCheck.username.in_(codes)).delete(synchronize_session=False)
        RadReply.query.filter(RadReply.username.in_(codes)).delete(synchronize_session=False)
        RadUserGroup.query.filter(RadUserGroup.username.in_(codes)).delete(synchronize_session=False)
        Voucher.query.filter(Voucher.code.in_(codes)).delete(synchronize_session=False)
        db.session.commit()
    flash(tr('Deleted {n} unused vouchers from batch "{batch}".', n=len(codes), batch=batch), 'success')
    return redirect(url_for('vouchers'))


# Public guest portal
def _hotspot_settings(tenant):
    if tenant is None or tenant.slug == migrations.DEFAULT_TENANT_SLUG:
        defaults = {'name': Config.HOTSPOT_NAME, 'ssid': Config.HOTSPOT_SSID,
                    'support': Config.HOTSPOT_SUPPORT, 'terms': Config.HOTSPOT_TERMS}
    else:
        defaults = {'name': tenant.name, 'ssid': '', 'support': '', 'terms': Config.HOTSPOT_TERMS}
    if tenant is None:
        return {**defaults, 'currency': Config.HOTSPOT_CURRENCY}
    return {
        'name': tenant.hotspot_name or defaults['name'],
        'ssid': defaults['ssid'],
        'support': tenant.support_phone or defaults['support'],
        'terms': tenant.terms or defaults['terms'],
        'currency': tenant.currency,
    }


def _is_gateway_url(url):
    """Only post codes to a local hotspot gateway or Meraki, never an arbitrary site."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == 'meraki.com' or host.endswith('.meraki.com') or host.endswith('.network-auth.com'):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_link_local
    except ValueError:
        return '.' not in host or host.endswith(('.local', '.lan', '.wifi'))


def portal_config(tenant):
    """Portal look and text for a tenant, as gateway/portal_ui.theme() expects."""
    hs = _hotspot_settings(tenant)
    cfg = {'name': hs['name'], 'support': hs['support'], 'terms': hs['terms'], 'ssid': hs['ssid'], 'logo_version': None}
    if tenant is not None:
        cfg.update(color=tenant.portal_color, style=tenant.portal_style, title=tenant.portal_title,
                   message=tenant.portal_message, language=tenant.portal_language,
                   show_voucher=tenant.portal_show_voucher, show_packages=tenant.portal_show_packages,
                   package_layout=tenant.portal_package_layout or 'list', sms=_sms_on(tenant),
                   logo_version=int(tenant.portal_logo_at.timestamp()) if tenant.portal_logo_at else None)
    return cfg


def _offer_for(tenant_id, package, site_id, now=None):
    """The offer a guest buying this package at this site gets now (the newest that matches), or None."""
    now = now or datetime.utcnow()
    return Offer.query.filter(Offer.tenant_id == tenant_id, Offer.is_active.is_(True),
                              or_(Offer.package_id.is_(None), Offer.package_id == package.id),
                              or_(Offer.site_id.is_(None), Offer.site_id == site_id),
                              or_(Offer.starts_at.is_(None), Offer.starts_at <= now),
                              or_(Offer.ends_at.is_(None), Offer.ends_at > now)).order_by(Offer.id.desc()).first()


def _guest_packages(tenant, site_id):
    """The packages guests can buy at a site, as the login pages, the guest app and the gateway box show them:
    an offer's price and time already in, and its name in the description."""
    out, site = [], db.session.get(Site, site_id) if site_id else None
    for p in _site_packages(Package.query.filter_by(tenant_id=tenant.id, is_active=True, show_on_portal=True), site_id) \
            .order_by(Package.sort_order, Package.price):
        offer = _offer_for(tenant.id, p, site_id)
        price, minutes = offer.terms(p) if offer else (p.price, p.validity_minutes)
        if not _ruijie_can_use(site, minutes):
            continue
        note = f'🎁 {offer.name}' if offer else ''
        out.append({'id': p.id, 'name': p.name, 'description': ' · '.join(x for x in (note, p.description or '') if x),
                    'price': f'{price:.0f}', 'currency': p.currency, 'validity_minutes': minutes,
                    'validity': format_minutes(minutes), 'offer': offer.name if offer else '',
                    'old_price': f'{p.price:.0f}' if price != p.price else '',
                    'bonus_minutes': int(offer.bonus_minutes or 0) if offer else 0,
                    'discount_percent': int(offer.discount_percent or 0) if offer else 0})
    return out


def _portal_packages(tenant):
    if tenant is None:
        return []
    return [{'id': p.id, 'name': p.name, 'description': p.description or '', 'price': f'{p.price:.0f}',
             'currency': p.currency, 'validity_minutes': p.validity_minutes}
            for p in Package.query.filter_by(tenant_id=tenant.id, is_active=True, show_on_portal=True)
                                  .order_by(Package.sort_order, Package.price)]


PREVIEW_FIELDS = ('color', 'style', 'title', 'message', 'show_voucher', 'show_packages', 'package_layout')
# What a guest's equipment shows: Omada and Ruijie use SafeNet's pages, the SafeNet gateway its own copy of them,
# MikroTik (and other RADIUS routers) SafeNet's page for the code only, then the router's own status page.
EQUIPMENT = {'omada': 'TP-Link Omada', 'unifi': 'UniFi', 'ruijie': 'Ruijie / WiFiDog', 'hotspot': 'Grandstream, Cambium (RADIUS)', 'gateway': 'SafeNet gateway', 'mikrotik': 'MikroTik / other router'}

# In the settings preview: show a logo picked but not saved yet (sent by the settings page)
PREVIEW_LOGO_JS = """<script>window.addEventListener('message',function(ev){
if(ev.origin!==location.origin||!ev.data||typeof ev.data.logo!=='string'||ev.data.logo.indexOf('data:image/')!==0)return;
var box=document.querySelector('.logo');if(!box)return;var i=document.createElement('img');i.src=ev.data.logo;i.alt='';
box.textContent='';box.appendChild(i);});</script>"""


def _site_equipment(site, main_site_id=None):
    """Kinds of guest equipment set up at a site (see EQUIPMENT), most specific first."""
    own = or_(Gateway.site_id == site.id, *([Gateway.site_id.is_(None)] if site.id == main_site_id else []))
    kinds = []
    if site.omada_ready:
        kinds.append('omada')
    if site.wifidog_enabled:
        kinds.append('ruijie')
    if Gateway.query.filter(Gateway.tenant_id == site.tenant_id, Gateway.is_active.is_(True), own).count():
        kinds.append('gateway')
    if site.unifi_ready:
        kinds.append('unifi')
    if site.hotspot_enabled:
        kinds.append('hotspot')
    if Nas.query.filter(Nas.tenant_id == site.tenant_id, or_(Nas.vendor.is_(None), Nas.vendor != 'hotspot'),
                        or_(Nas.site_id == site.id, *([Nas.site_id.is_(None)] if site.id == main_site_id else []))).count():
        kinds.append('mikrotik')
    return kinds


@app.route('/portal', methods=['GET', 'POST'])
def portal():
    """Guest splash page with the tenant's branding (same design as the gateway).

    Gateways redirect here with their own login URL:
      MikroTik external login: ?link-login-only=...&link-orig=...&error=...
      Meraki sign-on splash:   ?login_url=...&continue_url=...
    Without one it shows how to connect with WPA2-Enterprise.
    ?preview=1&view=voucher|buy|wait|online renders a screen for the settings page;
    unsaved settings can be passed as query parameters in preview mode.
    """
    slug = request.args.get('t', migrations.DEFAULT_TENANT_SLUG)[:64]
    tenant = Tenant.query.filter_by(slug=slug).first()
    cfg = portal_config(tenant)
    preview = request.args.get('preview') == '1'
    if request.method == 'POST' and not preview:          # only the preview's simulated forms post here
        abort(405)
    own_team = (current_user.is_authenticated and tenant is not None and
                (current_user.tenant_id == tenant.id or current_user.is_superadmin))
    if preview and own_team:            # unsaved settings: only the business's own team can try them out
        for key in PREVIEW_FIELDS:
            if key in request.args:
                value = request.args[key][:300]
                cfg[key] = value == '1' if key.startswith('show_') else value
    if cfg.get('logo_version') and tenant is not None and not (preview and request.args.get('nologo') == '1'):
        cfg['logo_url'] = url_for('portal_logo', slug=tenant.slug, v=cfg['logo_version'])
    th = portal_ui.theme(cfg)
    wanted = request.args.get('lang')
    lang = wanted if wanted in portal_ui.LANGS else request.cookies.get('sn_lang') if request.cookies.get('sn_lang') in portal_ui.LANGS else th['language']
    mikrotik_login = request.args.get('link-login-only', '')
    meraki_login = request.args.get('login_url', '')
    gateway = None
    if mikrotik_login and _is_gateway_url(mikrotik_login):
        gateway = {'action': mikrotik_login, 'next_field': 'dst', 'next_value': request.args.get('link-orig', '')}
        passthrough = ('link-login-only', 'link-orig', 'error')
    elif meraki_login and _is_gateway_url(meraki_login):
        gateway = {'action': meraki_login, 'next_field': 'success_url', 'next_value': request.args.get('continue_url', '')}
        passthrough = ('login_url', 'continue_url')
    else:
        passthrough = ()
    # The language switch only repeats parameters we trust
    lang_url = url_for('portal', t=slug, **{k: request.args[k] for k in passthrough if k in request.args})

    if preview:
        html_out = _portal_preview(tenant, th, lang, _preview_url(slug)) + PREVIEW_LOGO_JS
    else:
        if gateway:
            html_out = portal_ui.login_page(th, lang, external=gateway, buy_enabled=False, tab='voucher',
                                            error=request.args.get('error', '')[:200], lang_url=lang_url,
                                            android_app=_android_app_link())
        else:
            html_out = portal_ui.instructions_page(th, lang, lang_url=lang_url)
    resp = make_response(html_out)
    resp.headers['Cache-Control'] = 'no-store'
    if wanted in portal_ui.LANGS:
        resp.set_cookie('sn_lang', wanted, max_age=31536000, samesite='Lax')
    return resp


def _preview_url(slug, **over):
    """This preview screen's URL (settings kept), for the simulated forms and links."""
    args = {k: v for k, v in request.args.items() if k not in ('view', 'pkg', 'gift', 'lang', 't', 'preview')}
    args.update({k: v for k, v in over.items() if v not in (None, '')})
    return url_for('portal', t=slug, preview=1, **args)


def _preview_voucher(tenant, code):
    """(error, seconds left) for a code typed in the preview. Real codes are checked (but not used) only for the
    tenant's own staff; anything else is accepted as a 1-hour example."""
    if current_user.is_authenticated and tenant is not None and current_user.tenant_id == tenant.id:
        v = Voucher.query.filter_by(tenant_id=tenant.id, code=code).first()
        if v is None:
            return "That code isn't valid. Check it and try again.", 0
        if v.status == 'disabled' or (v.expires_at and v.expires_at <= datetime.utcnow()):
            return 'Voucher expired or disabled', 0
        left = (v.expires_at - datetime.utcnow()).total_seconds() if v.expires_at else v.validity_minutes * 60
        return None, int(left)
    return None, 3600


def _portal_preview(tenant, th, lang, here):
    """A guest's screens exactly as they would see them at one site, on one kind of equipment (settings page preview).
    The forms work: choosing a package, paying, a voucher code or buying for a friend walk through the same checks and
    screens as the real thing, but nothing is charged and nobody is let online."""
    slug = tenant.slug if tenant is not None else migrations.DEFAULT_TENANT_SLUG
    url = lambda **over: _preview_url(slug, **over)
    view = request.args.get('view', 'buy')
    equip = request.args.get('equip') if request.args.get('equip') in EQUIPMENT else 'gateway'
    site = None
    if tenant is not None:
        site = Site.query.filter_by(id=request.args.get('site', type=int), tenant_id=tenant.id).first() or tenant_sites(tenant.id)[0]
    if tenant is None:
        packages, buy_enabled = [{'id': 1, 'name': '1 Day', 'price': '1000', 'currency': 'TZS', 'validity_minutes': 1440}], True
    else:
        packages = _guest_packages(tenant, site.id)
        buy_enabled = paylib.is_ready(_tenant_account(tenant))
    sample = packages[0] if packages else {'id': 0, 'name': '1 Day', 'price': '1000', 'currency': 'TZS', 'validity_minutes': 1440}
    networks = payment_networks(tenant) if tenant else payment_networks()
    gateway = equip == 'gateway'
    mikrotik = equip == 'mikrotik'
    code = '48291175'
    form = request.form if request.method == 'POST' else {}

    def login(error='', tab=None):
        if mikrotik:     # the router posts the code itself: vouchers only, no buying on this page
            return portal_ui.login_page(th, lang, external={'action': url(view='sim-login'), 'next_field': 'dst', 'next_value': ''},
                                        buy_enabled=False, tab='voucher', error=error, preview=True, simulate=True, lang_url=here)
        return portal_ui.login_page(th, lang, packages=packages, tab=tab, error=error, preview=True, simulate=True,
                                    buy_enabled=buy_enabled, lang_url=here, networks=networks,
                                    action=url(view='sim-login'), buy_action=url(view='sim-buy'),
                                    trial=_guest_trial(tenant, site) if equip in ('omada', 'unifi', 'ruijie', 'hotspot', 'mikrotik', 'gateway') else None,
                                    trial_action=url(view='sim-login'), logo_base=url_for('static', filename='img/'))

    def online(user, seconds, new_code=None):
        if mikrotik:
            body = (f'<div class="center"><div class="state-ic ok">{portal_ui.icon("check", 36, 2.6)}</div>'
                    f'<h2>{portal_ui.t(lang, "online")}</h2><p class="lead">After logging in, guests see the MikroTik '
                    f'router\'s own status page (from its hotspot files), not a SafeNet page.</p>'
                    f'<a class="btn ghost" href="{portal_ui.e(url(view="voucher"))}">Start again</a></div>')
            return portal_ui.page(th, lang, body, hero_extra=False, preview=True, lang_url=here)
        return portal_ui.status_page(th, lang, user=user, remaining=seconds, total=seconds if gateway else None,
                                     new_code=new_code, preview=True, logout=gateway, lang_url=here)

    def by_id(pid):
        return next((p for p in packages if str(p['id']) == str(pid)), None)

    if view == 'sim-login':
        if not form.get('agree'):
            return login('Please accept the terms of use to continue.', 'voucher')
        typed = re.sub(r'\s+', '', form.get('code') or '')[:32] or (form.get('username') or '').strip()[:64]
        if not typed:
            return login('Enter your voucher code.', 'voucher')
        error, seconds = _preview_voucher(tenant, typed)
        return login(error, 'voucher') if error else online(typed, seconds)

    if view == 'sim-buy' and not mikrotik:
        package = by_id(form.get('package_id'))
        if not (buy_enabled and packages) or package is None:
            return login('Choose a package.', 'buy')
        if not form.get('agree'):
            return login('Please accept the terms of use to continue.', 'buy')
        network = (form.get('network') or '')[:16] or None
        if networks and not network:
            return login('Choose your mobile-money network.', 'buy')
        phone = _normalize_tz_phone(form.get('phone', ''))
        if not phone:
            return login('Enter a valid mobile number, e.g. 0712 345 678.', 'buy')
        problem = check_network(phone, network, Decimal(package['price']), package['currency'], networks=networks)
        if problem:
            return login(problem, 'buy')
        friend = ''
        if form.get('gift'):
            friend = _normalize_tz_phone(form.get('gift_phone', '')) or ''
            if not friend:
                return login("Enter your friend's mobile number, e.g. 0712 345 678.", 'buy')
            friend = '' if friend == phone else friend
        return portal_ui.waiting_page(th, lang, ref='PREVIEW', lang_url=here, preview=True,
                                      next_url=url(view='sim-paid', pkg=package['id'], gift=friend),
                                      info={'amount': package['price'], 'currency': package['currency'], 'phone': phone,
                                            'package': package['name'], 'gift_phone': friend})

    if view == 'sim-paid':
        package = by_id(request.args.get('pkg')) or sample
        friend = _normalize_tz_phone(request.args.get('gift', '')) or ''
        if friend:
            return portal_ui.gift_page(th, lang, code=code, friend=friend, package=package['name'], preview=True,
                                       base=url(view='buy'), lang_url=here)
        return online(code, package['validity_minutes'] * 60, new_code=code)

    # Screens picked from the tabs
    if view == 'online':
        return online(code, 5 * 3600 + 1200, new_code=None if mikrotik else code)
    if mikrotik:
        return login(tab='voucher')
    if view == 'wait':
        return portal_ui.waiting_page(th, lang, ref='PREVIEW', lang_url=here, preview=True,
                                      next_url=url(view='sim-paid', pkg=sample['id']),
                                      info={'amount': sample['price'], 'currency': sample['currency'], 'phone': '255712345678',
                                            'package': sample['name']})
    if view == 'gift':
        return portal_ui.gift_page(th, lang, code=code, friend='255712345678', package=sample['name'], preview=True,
                                   base=url(view='buy'), lang_url=here)
    return login(tab='voucher' if view == 'voucher' else 'buy')


def _logo_response(tenant):
    if tenant is None or not tenant.portal_logo_at:
        abort(404)
    data = db.session.query(Tenant.portal_logo).filter(Tenant.id == tenant.id).scalar()
    if not data:
        abort(404)
    return Response(data, mimetype=tenant.portal_logo_type or 'image/png',
                    headers={'Cache-Control': 'public, max-age=86400', 'X-Content-Type-Options': 'nosniff'})


# ---------------------------------------------------------------------------
# TP-Link Omada external portal: the controller sends guests here, SafeNet sells
# or checks the code, then tells the controller to let the guest online.
# ---------------------------------------------------------------------------
OMADA_PARAMS = ('clientMac', 'clientIp', 'apMac', 'gatewayMac', 'ssidName', 'radioId', 'vid', 'site', 'redirectUrl')
OMADA_DEFAULT_SECONDS = 86400
_omada_failures = {}


def _omada_site(token):
    site = Site.query.filter_by(portal_token=token[:24]).first() if token else None
    if site is None or not site.omada_ready:
        abort(404)
    tenant = db.session.get(Tenant, site.tenant_id)
    if tenant is None or tenant_blocked(tenant):
        abort(404)
    return site, tenant


def _omada_hosted_available():
    return bool(Config.OMADA_HOSTED_URL and Config.OMADA_HOSTED_USER and Config.OMADA_HOSTED_PASSWORD)


def _omada_controller(site):
    if site.omada_hosted:
        if not _omada_hosted_available():
            raise omada.OmadaError("SafeNet's Omada Controller is not set up on this server")
        return omada.Controller(Config.OMADA_HOSTED_URL, Config.OMADA_HOSTED_USER, Config.OMADA_HOSTED_PASSWORD)
    return omada.Controller(site.omada_url, site.omada_user, secretbox.decrypt(site.omada_password_enc),
                            verify_tls=site.omada_verify_tls, public_only=True)


def _omada_guest(token):
    """The Omada details of this guest, kept from the controller's redirect."""
    guest = session.get('omada') or {}
    return guest if guest.get('token') == token else {}


def _omada_too_many(key, limit):
    now = time.time()
    recent = [t for t in _omada_failures.get(key, []) if now - t < 300]
    _omada_failures[key] = recent
    return len(recent) >= limit


def _omada_page(site, tenant, **kw):
    return _hotspot_page(site, tenant, url_for('omada_portal', token=site.portal_token), **kw)


def _hotspot_page(site, tenant, base, *, view='login', error='', tab=None, external=None, **extra):
    """SafeNet's guest login/status/waiting page for a site, with its forms posting under `base`."""
    _site_seen(site.id if site is not None else None)
    cfg = portal_config(tenant)
    if cfg.get('logo_version'):
        cfg['logo_url'] = url_for('portal_logo', slug=tenant.slug, v=cfg['logo_version'])
    th = portal_ui.theme(cfg)
    wanted = request.args.get('lang')
    lang = wanted if wanted in portal_ui.LANGS else request.cookies.get('sn_lang') if request.cookies.get('sn_lang') in portal_ui.LANGS else th['language']
    if view == 'status':
        if extra.get('new_code'):          # just bought: Android phones go on to the SafeNet app on Google Play
            extra.setdefault('play_url', Config.PLAY_STORE_URL or None)
        if extra.get('user') and Voucher.query.filter_by(tenant_id=tenant.id, code=extra['user']).first():
            extra.setdefault('app_url', _guest_app_link(tenant, extra['user']))
        html_out = portal_ui.status_page(th, lang, base=base, logout=False, lang_url=base, **extra)
    elif view == 'wait':
        html_out = portal_ui.waiting_page(th, lang, base=base, lang_url=base, **extra)
    elif view == 'gift':
        html_out = portal_ui.gift_page(th, lang, base=base, lang_url=base, **extra)
    else:
        packages = _guest_packages(tenant, site.id)
        html_out = portal_ui.login_page(th, lang, packages=packages, error=error, tab=tab, external=external,
                                        trial=_guest_trial(tenant, site), trial_action=base + '/trial',
                                        action=base + '/login', buy_action=base + '/buy',
                                        buy_enabled=paylib.is_ready(_tenant_account(tenant)),
                                        lang_url=base, networks=payment_networks(tenant),
                                        logo_base=url_for('static', filename='img/'), android_app=_android_app_link())
    resp = make_response(html_out)
    resp.headers['Cache-Control'] = 'no-store'
    if wanted in portal_ui.LANGS:
        resp.set_cookie('sn_lang', wanted, max_age=31536000, samesite='Lax')
    return resp


_omada_site_names = {}   # controller site name/id a guest brought -> verified controller site id (hosted controller)


def _omada_site_matches(site, tenant, value):
    """On SafeNet's shared controller, the controller site in the guest's link must be this SafeNet site's:
    otherwise a code from one business could let someone online at another business's access points."""
    if not site.omada_hosted:
        return True                    # the tenant's own controller only has the tenant's sites
    value = (value or '').strip()
    if not value:
        return False
    if not site.omada_site_id:          # set up before SafeNet created controller sites: find ours by its name
        try:
            site.omada_site_id = _openapi().find_site(_omada_site_name(site, tenant)) or None
        except omada.OmadaError as e:
            log.warning('omada: could not find the controller site for site %s: %s', site.id, e)
        if not site.omada_site_id:
            return False
    if value == site.omada_site_id or value.lower() == _omada_site_name(site, tenant).lower():
        return True
    if value not in _omada_site_names:
        try:
            _omada_site_names[value] = _openapi().find_site(value) or ''
        except omada.OmadaError as e:
            log.warning('omada: could not check site %r: %s', value[:64], e)
            return False
    return _omada_site_names[value] == site.omada_site_id


def _omada_let_in(site, tenant, guest, username, password):
    """Check the code, then ask the controller to let the guest online. Returns (info, error)."""
    mac = guest.get('clientMac', '')
    if not _omada_site_matches(site, tenant, guest.get('site')):
        log.warning('omada: site %s got a guest from controller site %r', site.id, (guest.get('site') or '')[:64])
        return None, "This login page belongs to another Wi-Fi network. Reconnect to the Wi-Fi and try again."
    ok, message, info = _gateway_authenticate(tenant, username, password, mac, site)
    _log_auth(username, ok)
    if not ok:
        db.session.commit()
        return None, message
    seconds = info['session_timeout'] or OMADA_DEFAULT_SECONDS
    try:
        _omada_controller(site).authorize(mac, seconds, site=guest.get('site'), ap_mac=guest.get('apMac'),
                                          ssid=guest.get('ssidName'), radio_id=guest.get('radioId'),
                                          gateway_mac=guest.get('gatewayMac'), vid=guest.get('vid'))
    except omada.OmadaError as e:
        db.session.rollback()
        log.warning('Omada authorize for site %s failed: %s', site.id, e)
        site.omada_error = str(e)[:255]
        db.session.commit()
        return None, "Your code is fine, but the Wi-Fi didn't accept the login. Please try again in a minute."
    now = datetime.utcnow()
    sid = secrets.token_hex(8)
    db.session.add(RadAcct(acctsessionid=sid, acctuniqueid=hashlib.md5(f'omada:{site.id}:{sid}'.encode()).hexdigest(),
                           username=username[:64], nasipaddress=(request.remote_addr or '')[:15], groupname='',
                           acctterminatecause='', calledstationid=f'omada-{site.id}',
                           callingstationid=mac.upper().replace(':', '-')[:50],
                           framedipaddress=(guest.get('clientIp') or '')[:15], nasporttype='Wireless-802.11',
                           acctstarttime=now, acctupdatetime=now, acctsessiontime=0,
                           acctinputoctets=0, acctoutputoctets=0))
    site.omada_checked_at, site.omada_error = now, None
    db.session.commit()
    _omada_rate_async(site, mac, info.get('upload'), info.get('download'))
    return {'seconds': seconds, 'user': username}, None


@app.route('/omada/<token>')
def omada_portal(token):
    site, tenant = _omada_site(token)
    if request.args.get('clientMac'):
        session['omada'] = {'token': site.portal_token, **{k: request.args.get(k, '')[:500] for k in OMADA_PARAMS}}
        code = _returning_code(tenant.id, request.args.get('clientMac'), site)
        if code:
            guest = _omada_guest(site.portal_token)
            info, error = _omada_let_in(site, tenant, guest, code, code)
            if not error:
                log.info('omada: %s back online with %s', guest.get('clientMac'), code)
                return _omada_page(site, tenant, view='status', user=code, remaining=info['seconds'],
                                   dst=guest.get('redirectUrl', ''))
    return _omada_page(site, tenant)


@app.route('/omada/<token>/login', methods=['POST'])
def omada_login(token):
    site, tenant = _omada_site(token)
    guest = _omada_guest(site.portal_token)
    err = lambda m: _omada_page(site, tenant, error=m, tab='voucher')
    if not guest.get('clientMac'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    # Wrong codes: a few per phone, more per site (every guest there shares one public IP)
    key, site_key = f"{site.id}:{guest['clientMac']}", f'{site.id}:{_client_ip()}'
    if _omada_too_many(key, 6) or _omada_too_many(site_key, 60):
        return err('Too many wrong attempts. Please wait a few minutes and try again.')
    username = (request.form.get('username') or '').strip()[:64]
    password = request.form.get('password') or ''
    if not username:
        username = password = re.sub(r'\s+', '', request.form.get('code') or '')[:32]
    if not username:
        return err('Enter your voucher code.')
    info, error = _omada_let_in(site, tenant, guest, username, password)
    if error:
        _omada_failures.setdefault(key, []).append(time.time())
        _omada_failures.setdefault(site_key, []).append(time.time())
        return err(error)
    return _omada_page(site, tenant, view='status', user=info['user'], remaining=info['seconds'],
                       dst=guest.get('redirectUrl', ''))


@app.route('/omada/<token>/trial', methods=['POST'])
def omada_trial(token):
    site, tenant = _omada_site(token)
    guest = _omada_guest(site.portal_token)
    problem = _guest_trial_problem(tenant, guest.get('clientMac'), site)
    if problem:
        return _omada_page(site, tenant, error=problem, tab='buy')
    code = _guest_trial_code(tenant, site, guest['clientMac'])
    info, error = _omada_let_in(site, tenant, guest, code, code)
    if error:
        return _omada_page(site, tenant, error=error, tab='buy')
    return _omada_page(site, tenant, view='status', user=info['user'], remaining=info['seconds'], dst=guest.get('redirectUrl', ''))


@app.route('/omada/<token>/buy', methods=['POST'])
def omada_buy(token):
    site, tenant = _omada_site(token)
    guest = _omada_guest(site.portal_token)
    err = lambda m: _omada_page(site, tenant, error=m, tab='buy')
    if not guest.get('clientMac'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    package = _site_packages(Package.query.filter_by(id=request.form.get('package_id', type=int), tenant_id=tenant.id,
                                                     is_active=True, show_on_portal=True), site.id).first()
    if not package:
        return err('Choose a package.')
    phone = request.form.get('phone', '')        # 07..., 7..., +255... all fine (_start_purchase reads it)
    network = (request.form.get('network') or '')[:16] or None
    if payment_networks(tenant) and not network:
        return err('Choose your mobile-money network.')
    payment, error, _ = _start_purchase(tenant, site.id, package, phone, network, guest.get('clientMac'),
                                        guest.get('clientIp'), f'omada-{site.id}', gift_phone=_gift_phone_field())
    if error:
        return err(error)
    session['omada_ref'] = payment.reference
    return redirect(url_for('omada_wait', token=site.portal_token, ref=payment.reference))


@app.route('/omada/<token>/buy/wait')
def omada_wait(token):
    site, tenant = _omada_site(token)
    guest = _omada_guest(site.portal_token)
    ref = (request.args.get('ref') or '')[:20]
    if not guest.get('clientMac') or session.get('omada_ref') != ref:
        return redirect(url_for('omada_portal', token=site.portal_token))
    payment = _refresh_payment(ref)
    if payment is None or payment.tenant_id != tenant.id:
        return redirect(url_for('omada_portal', token=site.portal_token))
    if payment.status == 'paid' and payment.voucher and payment.gift_phone:
        session.pop('omada_ref', None)
        return _omada_page(site, tenant, view='gift', code=payment.voucher.code, friend=payment.gift_phone,
                           package=payment.package_name)
    if payment.status == 'paid' and payment.voucher:
        code = payment.voucher.code
        session.pop('omada_ref', None)
        info, error = _omada_let_in(site, tenant, guest, code, code)
        if error:
            return _omada_page(site, tenant, error=f'Payment received. Your voucher code is {code}. {error}', tab='voucher')
        return _omada_page(site, tenant, view='status', user=code, remaining=info['seconds'], new_code=code,
                           dst=guest.get('redirectUrl', ''))
    if payment.status in ('failed', 'review'):
        session.pop('omada_ref', None)
        return _omada_page(site, tenant, error=f"Payment not completed: {payment.message or 'The payment was not completed.'}", tab='buy')
    timed_out = (datetime.utcnow() - payment.created_at).total_seconds() > 120 and not request.args.get('again')
    return _omada_page(site, tenant, view='wait', ref=ref, timed_out=timed_out,
                       info={'amount': f'{payment.charged:.0f}', 'currency': payment.currency, 'phone': payment.phone,
                             'package': payment.package_name, 'gift_phone': payment.gift_phone or ''})


# ---------------------------------------------------------------------------
# MikroTik hotspot with SafeNet's login page: the router's login.html (fetched from SafeNet by the setup script)
# sends guests to /mikrotik/<site token>/ with the router's login link; guests buy with mobile money or type a
# voucher there, and the code is posted back to the router, which asks SafeNet's RADIUS as before.
# ---------------------------------------------------------------------------
MIKROTIK_LOGIN_HTML = '''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wi-Fi</title><meta http-equiv="pragma" content="no-cache"><meta http-equiv="expires" content="-1"></head>
<body style="font-family:sans-serif;text-align:center;padding-top:40px">
<!-- SafeNet: guests log in on SafeNet's page; the router fills in its own values below -->
<form name="sn" action="{action}" method="get">
<input type="hidden" name="link-login-only" value="$(link-login-only)">
<input type="hidden" name="link-orig" value="$(link-orig)">
<input type="hidden" name="mac" value="$(mac)">
<input type="hidden" name="ip" value="$(ip)">
<input type="hidden" name="error" value="$(error)">
<noscript><button type="submit">Continue</button></noscript>
</form>
<script>document.sn.submit();</script>
</body></html>
'''


def _mikrotik_site(token):
    site = Site.query.filter_by(portal_token=(token or '')[:24]).first()
    tenant = db.session.get(Tenant, site.tenant_id) if site else None
    if site is None or tenant is None or tenant_blocked(tenant):
        abort(404)
    return site, tenant


def _mikrotik_guest(token):
    """The router's login link and the guest's device, kept from the router's first redirect."""
    return session.get(f'mk_{token}') or {}


def _mikrotik_page(site, tenant, **kw):
    guest = _mikrotik_guest(site.portal_token)
    external = {'action': guest['login'], 'next_field': 'dst', 'next_value': guest.get('orig', '')} if guest.get('login') else None
    return _hotspot_page(site, tenant, url_for('mikrotik_portal', token=site.portal_token), external=external, **kw)


@app.route('/mikrotik/<token>/login.html')
def mikrotik_login_file(token):
    """The hotspot's login.html, fetched onto the router by the setup script."""
    site, _tenant = _mikrotik_site(token)
    base = Config.PUBLIC_URL or request.host_url.rstrip('/')
    resp = make_response(MIKROTIK_LOGIN_HTML.replace('{action}', base + url_for('mikrotik_portal', token=site.portal_token)))
    resp.headers['Content-Type'] = 'text/html; charset=utf-8'
    return resp


@app.route('/mikrotik/<token>')
def mikrotik_portal(token):
    site, tenant = _mikrotik_site(token)
    login = request.args.get('link-login-only', '')
    if login:
        if not _is_gateway_url(login):
            abort(400)
        known = _mikrotik_guest(token)          # values the router left empty this time stay as they were
        session[f'mk_{token}'] = {'login': login[:300], 'orig': request.args.get('link-orig', '')[:500] or known.get('orig', ''),
                                  'mac': request.args.get('mac', '')[:17] or known.get('mac', ''),
                                  'ip': request.args.get('ip', '')[:45] or known.get('ip', '')}
        error = request.args.get('error', '')[:200]
        return redirect(url_for('mikrotik_portal', token=token, error=error or None, lang=request.args.get('lang')))
    guest = _mikrotik_guest(token)
    if not guest.get('login'):
        return _mikrotik_page(site, tenant, error='Please connect to the Wi-Fi again and open any website to get here.')
    if not request.args.get('error'):
        # a phone that paid and still has time: logged straight back in, no login page (if the router turns the code
        # down it comes back with an error, and then the page is shown)
        code = _returning_code(tenant.id, guest.get('mac'), site)
        if code:
            return _mikrotik_connect(site, tenant, guest, code, message='welcome_back', delay=0)
    return _mikrotik_page(site, tenant, error=request.args.get('error', '')[:200], tab='voucher' if request.args.get('error') else None)


@app.route('/mikrotik/<token>/buy', methods=['POST'])
def mikrotik_buy(token):
    site, tenant = _mikrotik_site(token)
    guest = _mikrotik_guest(token)
    err = lambda m: _mikrotik_page(site, tenant, error=m, tab='buy')
    if not guest.get('login'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    package = _site_packages(Package.query.filter_by(id=request.form.get('package_id', type=int), tenant_id=tenant.id,
                                                     is_active=True, show_on_portal=True), site.id).first()
    if not package:
        return err('Choose a package.')
    network = (request.form.get('network') or '')[:16] or None
    if payment_networks(tenant) and not network:
        return err('Choose your mobile-money network.')
    payment, error, _ = _start_purchase(tenant, site.id, package, request.form.get('phone', ''), network, guest.get('mac'),
                                        guest.get('ip'), 'mikrotik', gift_phone=_gift_phone_field())
    if error:
        return err(error)
    session['mk_ref'] = payment.reference
    return redirect(url_for('mikrotik_wait', token=token, ref=payment.reference))


@app.route('/mikrotik/<token>/trial', methods=['POST'])
def mikrotik_trial(token):
    site, tenant = _mikrotik_site(token)
    guest = _mikrotik_guest(token)
    problem = _guest_trial_problem(tenant, guest.get('mac') if guest.get('login') else None, site)
    if problem:
        return _mikrotik_page(site, tenant, error=problem, tab='buy')
    return _mikrotik_connect(site, tenant, guest, _guest_trial_code(tenant, site, guest['mac']), message='trial_ok')


@app.route('/mikrotik/<token>/buy/wait')
def mikrotik_wait(token):
    site, tenant = _mikrotik_site(token)
    guest = _mikrotik_guest(token)
    ref = (request.args.get('ref') or '')[:20]
    if not guest.get('login') or session.get('mk_ref') != ref:
        return redirect(url_for('mikrotik_portal', token=token))
    payment = _refresh_payment(ref)
    if payment is None or payment.tenant_id != tenant.id:
        return redirect(url_for('mikrotik_portal', token=token))
    if payment.status == 'paid' and payment.voucher and payment.gift_phone:
        session.pop('mk_ref', None)
        return _mikrotik_page(site, tenant, view='gift', code=payment.voucher.code, friend=payment.gift_phone,
                              package=payment.package_name)
    if payment.status == 'paid' and payment.voucher:
        session.pop('mk_ref', None)
        return _mikrotik_connect(site, tenant, guest, payment.voucher.code)
    if payment.status in ('failed', 'review'):
        session.pop('mk_ref', None)
        return _mikrotik_page(site, tenant, error=f"Payment not completed: {payment.message or 'The payment was not completed.'}", tab='buy')
    timed_out = (datetime.utcnow() - payment.created_at).total_seconds() > 120 and not request.args.get('again')
    return _mikrotik_page(site, tenant, view='wait', ref=ref, timed_out=timed_out,
                          info={'amount': f'{payment.charged:.0f}', 'currency': payment.currency, 'phone': payment.phone,
                                'package': payment.package_name, 'gift_phone': payment.gift_phone or ''})


def _mikrotik_connect(site, tenant, guest, code, message='paid_ok', delay=1200):
    """Paid (or a free trial): show the code and log the phone in on the router with it (the router asks SafeNet's RADIUS)."""
    cfg = portal_config(tenant)
    if cfg.get('logo_version'):
        cfg['logo_url'] = url_for('portal_logo', slug=tenant.slug, v=cfg['logo_version'])
    th = portal_ui.theme(cfg)
    lang = request.cookies.get('sn_lang') if request.cookies.get('sn_lang') in portal_ui.LANGS else th['language']
    t = lambda key: portal_ui.t(lang, key)
    e = portal_ui.e
    body = (f'<div class="alert ok" role="alert">{portal_ui.icon("check", 18)}<span>{t(message)}</span></div>'
            f'<div class="codebox"><div><small>{t("your_code")}</small><b id="vcode">{e(code)}</b></div></div>'
            f'<p class="hint" style="margin-top:6px">{t("keep_code")}</p>'
            f'<form id="mk" method="post" action="{e(guest["login"])}">'
            f'<input type="hidden" name="username" value="{e(code)}"><input type="hidden" name="password" value="{e(code)}">'
            f'<input type="hidden" name="dst" value="{e(guest.get("orig", ""))}">'
            f'<button class="btn" type="submit">{portal_ui.icon("wifi", 20, 2.4)} {t("connect")}</button></form>'
            f'<script>setTimeout(function(){{document.getElementById("mk").submit();}},{int(delay)});</script>')
    resp = make_response(portal_ui.page(th, lang, body, hero_extra=False, lang_url=url_for('mikrotik_portal', token=site.portal_token)))
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ---------------------------------------------------------------------------
# Omada access points managed from SafeNet alone (Open API on SafeNet's controller):
# SafeNet creates the controller site, the guest Wi-Fi and the portal, and adopts
# the tenant's access points. Tenants never open the controller.
# ---------------------------------------------------------------------------
OMADA_STATUS = {0: ('Offline', 'secondary'), 1: ('Online', 'success'), 2: ('Waiting to be added', 'warning'),
                3: ('Not responding', 'warning'), 4: ('Isolated', 'danger')}
OMADA_DETAIL = {10: 'Setting up', 11: 'Setting up', 12: 'Updating firmware', 13: 'Restarting', 22: 'Adding',
                23: 'Adding', 24: 'Adding failed', 25: 'Adding failed', 26: 'Managed by another controller',
                27: 'Managed by another controller'}


def _omada_openapi_available():
    return bool(_omada_hosted_available() and Config.OMADA_OPENAPI_CLIENT_ID and Config.OMADA_OPENAPI_CLIENT_SECRET)


_openapi_clients = {}


def _openapi():
    """One client per controller/app, so its access token is reused until it expires."""
    key = (Config.OMADA_HOSTED_URL, Config.OMADA_OPENAPI_CLIENT_ID, Config.OMADA_OPENAPI_CLIENT_SECRET)
    if key not in _openapi_clients:
        _openapi_clients[key] = omada.OpenApi(*key)
    return _openapi_clients[key]


OMADA_SYNC_SECONDS = 60      # how often guests' data usage is read from SafeNet's controller


def _omada_guest_check(site, mac, now=None):
    """What SafeNet knows about a phone the controller shows at this site: (username or None, what it is, why).
    username is the valid voucher code or customer account it may use; None means it has no valid voucher."""
    now = now or datetime.utcnow()
    mac = (mac or '').upper().replace(':', '-')
    station = f'omada-{site.id}'
    last = RadAcct.query.filter(RadAcct.calledstationid == station, RadAcct.callingstationid == mac) \
        .order_by(RadAcct.acctstarttime.desc()).first()
    account = RadUser.query.filter_by(tenant_id=site.tenant_id, username=last.username).first() if last else None
    if account is not None:
        if account.is_active and not (account.expires_at and account.expires_at <= now):
            return account.username, account, 'customer account'
        return None, account, 'customer account disabled or expired'
    code = _returning_code(site.tenant_id, mac, site)      # a voucher this phone may still use here
    voucher = Voucher.query.filter_by(tenant_id=site.tenant_id, code=code).first() if code else None
    if voucher is not None and voucher.state == 'active':
        return voucher.code, voucher, 'voucher'
    previous = Voucher.query.filter_by(tenant_id=site.tenant_id, code=last.username).first() if last else None
    if previous is not None:
        return None, previous, f'voucher {previous.state}'
    return None, None, 'no voucher known for this phone'


OMADA_GONE_MINUTES = 10
OMADA_GUEST_STATES = {0: ('Connected', 'secondary'), 1: ('At the login page', 'warning'), 2: ('Logged in', 'success'),
                      3: ('No login needed', 'info')}      # a phone missing from the controller this long has left (short drops don't end a session)
OMADA_AUTHORIZED = 2         # the controller's authStatus for a guest let online through the portal


OMADA_SCAN_MINUTES = 10      # how often the access points look for guests' own hotspots


def _omada_sync_site(site, api=None, now=None):
    """Copy each Omada guest's data usage from SafeNet's controller into their session, keep it 'online' while the
    phone is connected, close it when the phone has been gone a while, and open it again when the controller lets
    the phone back online by itself (it keeps paid phones authorized, so they don't pass the login page again).
    Commits."""
    now = now or datetime.utcnow()
    if not site.omada_site_id:
        return 0
    api = api or _openapi()
    seen = {}
    for c in api.clients(site.omada_site_id):
        mac = str(c.get('mac') or '').upper().replace(':', '-')
        if mac:
            seen[mac] = c
    station = f'omada-{site.id}'
    rows = RadAcct.query.filter(RadAcct.calledstationid == station, RadAcct.acctstoptime.is_(None)).all()
    authorized = lambda c: c is not None and c.get('active') is not False and c.get('authStatus') == OMADA_AUTHORIZED

    done = set()

    def cut_off(mac, why):
        """The controller keeps phones in for its own portal time (a day): end it when SafeNet's time is up."""
        if mac.upper() in done:
            return
        done.add(mac.upper())
        try:
            api.unauth(site.omada_site_id, mac)
            log.info('omada: site %s: cut off %s (%s)', site.id, mac, why)
        except omada.OmadaError as e:
            log.warning('omada: site %s: could not cut off %s: %s', site.id, mac, e)

    # sessions whose voucher has ended (time up or disabled): close them and take the phone offline
    for row in list(rows):
        voucher = Voucher.query.filter_by(tenant_id=site.tenant_id, code=row.username).first()
        if voucher is not None and voucher.state in ('expired', 'disabled'):
            row.acctstoptime, row.acctterminatecause = now, 'Session-Timeout' if voucher.state == 'expired' else 'Admin-Reset'
            rows.remove(row)
            if authorized(seen.get((row.callingstationid or '').upper())):
                cut_off(row.callingstationid, f'voucher {voucher.code} {voucher.state}')
    open_macs = {(r.callingstationid or '').upper() for r in rows}

    # online through the portal but without an open session: count it on a valid voucher or account, else cut it off
    for mac, c in seen.items():
        if mac in open_macs or mac in done or not authorized(c):
            continue
        username, _thing, why = _omada_guest_check(site, mac, now)
        if username is None:
            cut_off(mac, why)
            continue
        last = RadAcct.query.filter(RadAcct.calledstationid == station, RadAcct.callingstationid == mac) \
            .order_by(RadAcct.acctstarttime.desc()).first()
        sid = secrets.token_hex(8)
        row = RadAcct(acctsessionid=sid, acctuniqueid=hashlib.md5(f'omada:{site.id}:{sid}'.encode()).hexdigest(),
                      username=username, nasipaddress=(last.nasipaddress if last else '') or '', groupname='', acctterminatecause='',
                      calledstationid=station, callingstationid=mac, framedipaddress=str(c.get('ip') or '')[:15],
                      nasporttype='Wireless-802.11', acctstarttime=now, acctupdatetime=now, acctsessiontime=0,
                      acctinputoctets=0, acctoutputoctets=0)
        db.session.add(row)
        db.session.flush()
        rows.append(row)
        log.info('omada: %s online on %s without the login page; session opened', mac, username)

    # hotspot sharing: a guest's PC or phone making its own Wi-Fi (the access points hear it as a rogue AP)
    tenant = db.session.get(Tenant, site.tenant_id)
    if tenant is not None and tenant.block_tethering:
        try:                       # an extra: it never stops the usage sync
            if not site.omada_scanned_at or (now - site.omada_scanned_at).total_seconds() >= OMADA_SCAN_MINUTES * 60:
                site.omada_scanned_at = now          # the access points look around; the results are read from next minute
                api.scan_rogue_aps(site.omada_site_id)
            seen_since = (time.time() - OMADA_SCAN_MINUTES * 2 * 60) * 1000      # Omada's lastSeen is ms since 1970 (UTC)
            rogues = [r for r in api.rogue_aps(site.omada_site_id) or []
                      if not r.get('lastSeen') or float(r['lastSeen']) >= seen_since]   # hotspots still on, not old sightings
        except Exception as e:
            log.info('omada: site %s: rogue APs not readable: %s', site.id, e)
            rogues = []
        for rogue in rogues:
            bssid = rogue.get('bssid') or rogue.get('mac') or rogue.get('apMac')
            for mac, c in seen.items():
                if mac in done or not authorized(c) or not omada.own_hotspot(bssid, mac):
                    continue
                cut_off(mac, f'shared the Wi-Fi through its own hotspot "{rogue.get("ssid") or bssid}"')
                for row in [r for r in rows if (r.callingstationid or '').upper() == mac]:
                    row.acctstoptime, row.acctterminatecause = now, 'Admin-Reset'
                    rows.remove(row)
                    voucher = Voucher.query.filter_by(tenant_id=site.tenant_id, code=row.username).first()
                    if voucher is not None and voucher.status != 'disabled':
                        voucher.status, voucher.disabled_reason = 'disabled', 'Shared the Wi-Fi through a hotspot'
                        log.warning('omada: site %s: voucher %s disabled: %s shared it through hotspot %r',
                                    site.id, voucher.code, mac, rogue.get('ssid'))

    counters = {c.radacct_id: c for c in OmadaCounter.query.filter(OmadaCounter.radacct_id.in_([r.radacctid for r in rows]))} if rows else {}
    for row in rows:
        c = seen.get((row.callingstationid or '').upper())
        if c is None or c.get('active') is False:
            # not seen: only gone after a while (walking between rooms, a sleeping phone)
            last_seen = row.acctupdatetime or row.acctstarttime or now
            if (now - last_seen).total_seconds() > OMADA_GONE_MINUTES * 60:
                row.acctstoptime = last_seen
                row.acctterminatecause = 'Lost-Carrier'
            continue
        down, up = int(c.get('trafficDown') or 0), int(c.get('trafficUp') or 0)
        last = counters.get(row.radacctid)
        if last is None:
            last = OmadaCounter(radacct_id=row.radacctid, down=0, up=0)
            db.session.add(last)
        # the controller's counters restart when the phone reconnects: then all of the new count is new usage
        row.acctoutputoctets = (row.acctoutputoctets or 0) + (down - last.down if down >= last.down else down)
        row.acctinputoctets = (row.acctinputoctets or 0) + (up - last.up if up >= last.up else up)
        last.down, last.up = down, up
        row.acctupdatetime = now
        row.acctsessiontime = int((now - row.acctstarttime).total_seconds()) if row.acctstarttime else row.acctsessiontime
        if c.get('ip'):
            row.framedipaddress = str(c['ip'])[:15]
    db.session.commit()
    return len(rows)


def _omada_sync_due():
    """Sync every hosted Omada site, at most once a minute across all web workers."""
    cutoff = datetime.utcnow() - timedelta(seconds=OMADA_SYNC_SECONDS)
    # every hosted site (not only those with open sessions: phones the controller lets back in must be found too)
    site_ids = [sid for (sid,) in db.session.query(Site.id).filter(Site.omada_hosted.is_(True), Site.omada_site_id.isnot(None))]
    for sid in site_ids:
        # claim the site (another worker may be doing the same)
        claimed = Site.query.filter(Site.id == sid, or_(Site.omada_synced_at.is_(None), Site.omada_synced_at < cutoff)) \
            .update({'omada_synced_at': datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        if claimed:
            try:
                site = db.session.get(Site, sid)
                _omada_sync_site(site)
                Site.query.filter_by(id=sid).update({'omada_checked_at': datetime.utcnow(), 'omada_error': None})
                db.session.commit()
            except Exception as e:          # the controller may be restarting: try again next minute
                db.session.rollback()
                log.warning('omada usage sync for site %s failed: %s', sid, e)
                Site.query.filter_by(id=sid).update({'omada_error': safetext.clean(f'Reading guests from the controller failed: {e}')[:255]})
                db.session.commit()


_omada_kicked_at = [0.0]


def _omada_sync_soon():
    """Also check Omada sites while someone watches Live or the dashboard (not only from the background job):
    at most every 30 s per worker, in the background so the page stays fast."""
    if not (Config.OMADA_OPENAPI_CLIENT_ID and Config.OMADA_HOSTED_URL) or app.config.get('TESTING'):
        return
    if time.time() - _omada_kicked_at[0] < 30:
        return
    _omada_kicked_at[0] = time.time()

    def run():
        try:
            with app.app_context():
                _omada_sync_due()
        except Exception:
            log.exception('omada usage sync failed')
    threading.Thread(target=run, daemon=True).start()


def _omada_sync_loop():
    while True:
        time.sleep(OMADA_SYNC_SECONDS)
        try:
            with app.app_context():
                _omada_sync_due()
        except Exception:
            log.exception('omada usage sync failed')


def start_background_jobs():
    """Run by each gunicorn worker (see the bottom of this file)."""
    if Config.OMADA_OPENAPI_CLIENT_ID and Config.OMADA_HOSTED_URL:
        threading.Thread(target=_omada_sync_loop, name='omada-usage', daemon=True).start()
    threading.Thread(target=_unifi_sync_loop, name='unifi-usage', daemon=True).start()   # hosted and own controllers
    threading.Thread(target=_daily_summary_loop, name='daily-summary', daemon=True).start()
    threading.Thread(target=_ruijie_loop, name='ruijie-cloud', daemon=True).start()
    threading.Thread(target=_payments_sync_loop, name='payments-sync', daemon=True).start()
    threading.Thread(target=_alerts_loop, name='alerts', daemon=True).start()
    threading.Thread(target=_mikrotik_loop, name='mikrotik', daemon=True).start()


def _openapi_admin():
    """SafeNet's controller signed in as an administrator (Platform: Billing -> Omada controller admin access),
    needed for business logins. None until that's set."""
    user = db.session.get(PlatformSetting, 'omada_admin_user')
    password = _setting_secret('omada_admin_password')
    if not (user and user.value and password and Config.OMADA_HOSTED_URL):
        return None
    app_id = db.session.get(PlatformSetting, 'omada_ac_client_id')
    client_id = app_id.value if app_id and app_id.value else Config.OMADA_OPENAPI_CLIENT_ID
    secret = _setting_secret('omada_ac_client_secret') or Config.OMADA_OPENAPI_CLIENT_SECRET
    key = (Config.OMADA_HOSTED_URL, client_id, secret, user.value, password)
    if key not in _openapi_clients:
        _openapi_clients[key] = omada.OpenApiAdmin(*key)
    return _openapi_clients[key]


def _omada_site_name(site, tenant):
    many = Site.query.filter_by(tenant_id=tenant.id).count() > 1
    return (f'{tenant.name} - {site.name}' if many else tenant.name)[:64]


def _omada_provision(site, tenant, wifi_name):
    """Create or update everything in the controller for this site. Raises OmadaError."""
    api = _openapi()
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
    site.omada_hosted = True
    if not site.omada_site_id:
        name = _omada_site_name(site, tenant)
        site_id = api.find_site(name)
        if not site_id:
            device_pw = omada.device_password()
            site_id = api.create_site(name, 'safenet', device_pw)
            site.omada_device_password_enc = secretbox.encrypt(device_pw)
        if not site_id:
            raise omada.OmadaError('the controller did not create the site')
        site.omada_site_id = site_id
    ssid_id = api.ensure_ssid(site.omada_site_id, wifi_name)
    public = Config.PUBLIC_URL.rstrip('/')
    api.ensure_portal(site.omada_site_id, ssid_id, f"{public}/omada/{site.portal_token}")
    api.ensure_pre_auth(site.omada_site_id, urlparse(public).hostname)
    others = [x.omada_site_id for x in Site.query.filter(Site.omada_site_id.isnot(None), Site.id != site.id)]
    api.ensure_operator_site(site.omada_site_id, Config.OMADA_HOSTED_USER, Config.OMADA_HOSTED_PASSWORD,
                             others[0] if others else site.omada_site_id)
    site.omada_ssid = wifi_name[:32]
    site.omada_checked_at, site.omada_error = datetime.utcnow(), None
    if tenant.omada_user_id:      # the business's own controller login sees this new site too
        try:
            _omada_login_sync(tenant)
        except omada.OmadaError as e:
            log.warning('omada: could not add site %s to the login of tenant %s: %s', site.id, tenant.id, e)


def _omada_rate_async(site, mac, upload, download):
    """Apply the package's speed limit to this guest (SafeNet's controller only)."""
    if not (site and site.omada_hosted and site.omada_site_id and mac and _omada_openapi_available()):
        return
    site_id = site.omada_site_id

    def run():
        try:
            _openapi().set_client_rate(site_id, mac, upload, download)
            log.info('omada speed for %s at %s: up %s down %s', mac, site_id, upload or '-', download or '-')
        except omada.OmadaError as e:
            log.warning('omada speed for %s failed: %s', mac, e)
    threading.Thread(target=run, daemon=True).start()


def _omada_unauth_async(site, mac):
    if not (site and site.omada_hosted and site.omada_site_id and mac and _omada_openapi_available()):
        return
    site_id = site.omada_site_id

    def run():
        try:
            _openapi().unauth(site_id, mac)
            log.info('omada unauth %s at %s', mac, site_id)
        except omada.OmadaError as e:
            log.warning('omada unauth %s failed: %s', mac, e)
    threading.Thread(target=run, daemon=True).start()


@app.route('/sites/<int:site_id>/wifi')
@login_required
@role_required('admin')
def site_wifi(site_id):
    site = owned_or_404(Site, site_id)
    if not _omada_openapi_available():
        flash(tr("Adding access points from SafeNet isn't switched on for this server yet."), 'warning')
        return redirect(url_for('sites_page'))
    devices, guests, error = _omada_site_now(site)
    return render_template('sites_wifi.html', site=site, devices=devices, error=error, guests=guests,
                           omada_host=Config.OMADA_HOSTED_HOST)


def _omada_site_now(site):
    """(access points, phones on the Wi-Fi, error) of a site on SafeNet's controller, read now."""
    devices, error = [], None
    if site.omada_site_id:
        try:
            devices = _openapi().devices(site.omada_site_id)
        except omada.OmadaError as e:
            error = str(e)
    for d in devices:
        label, color = OMADA_STATUS.get(d.get('status'), ('Unknown', 'secondary'))
        d['label'], d['color'] = tr(OMADA_DETAIL.get(d.get('detailStatus'), label)), color
    guests = []
    if site.omada_site_id and not error:
        try:
            clients = _openapi().clients(site.omada_site_id)
        except omada.OmadaError as e:
            clients, error = [], str(e)
        now = datetime.utcnow()
        for c in clients:
            if c.get('active') is False:
                continue
            mac = str(c.get('mac') or '').upper().replace(':', '-')
            state = OMADA_GUEST_STATES.get(c.get('authStatus'), ('?', 'secondary'))
            username, thing, why = _omada_guest_check(site, mac, now)
            left = int((thing.expires_at - now).total_seconds()) if isinstance(thing, Voucher) and thing.expires_at else None
            guests.append({'name': c.get('name') or mac, 'mac': mac, 'ip': c.get('ip') or '', 'state': tr(state[0]), 'color': state[1],
                           'authorized': c.get('authStatus') == OMADA_AUTHORIZED, 'username': username,
                           'code': thing.code if isinstance(thing, Voucher) else (thing.username if thing is not None else ''),
                           'left': format_minutes(left // 60) if left and left > 0 else '', 'why': why})
        guests.sort(key=lambda g: (not g['authorized'], g['username'] is not None, g['name']))
    return devices, guests, error


@app.route('/sites/<int:site_id>/wifi/setup', methods=['POST'])
@login_required
@role_required('admin')
def site_wifi_setup(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    if not _omada_openapi_available():
        abort(404)
    name = (request.form.get('wifi_name') or '').strip()[:32]
    if not name:
        flash(tr('Enter the Wi-Fi name guests will see.'), 'danger')
        return redirect(url_for('site_wifi', site_id=site.id))
    try:
        _omada_provision(site, current_tenant(), name)
        flash(tr('Your Wi-Fi "{name}" is ready. Now add your access point below.', name=name), 'success')
    except omada.OmadaError as e:
        site.omada_error = str(e)[:255]
        flash(tr('Could not set up the Wi-Fi: {error}', error=e), 'danger')
    db.session.commit()
    return redirect(url_for('site_wifi', site_id=site.id))


@app.route('/sites/<int:site_id>/wifi/adopt', methods=['POST'])
@login_required
@role_required('admin')
def site_wifi_adopt(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    if not _omada_openapi_available() or not site.omada_site_id:
        abort(404)
    back = redirect(url_for('site_wifi', site_id=site.id))
    api = _openapi()
    try:
        mac = api.mac(request.form.get('mac'))
        known = {(d.get('mac') or '').upper() for d in api.devices(site.omada_site_id)}
        if mac in known:
            flash(tr('{mac} is already one of your access points.', mac=mac), 'info')
            return back
        if mac not in {(d.get('mac') or '').upper() for d in api.pending(site.omada_site_id)}:
            flash(tr("SafeNet can't see {mac} yet. Check it is plugged in with internet and pointed to {host}, wait 2 minutes, then try again.",
                     mac=mac, host=Config.OMADA_HOSTED_HOST), 'warning')
            return back
        user, password = (request.form.get('username') or '').strip(), request.form.get('password') or ''
        api.adopt(site.omada_site_id, mac, user or None, password or None)
        result = {}
        for _ in range(8):
            time.sleep(1.5)
            result = api.adopt_result(site.omada_site_id, mac)
            if result.get('adoptErrorCode') is not None:
                break
        code = result.get('adoptErrorCode')
        if code == 0 or code is None:
            flash(tr('{mac} is being added. It restarts once and shows "Online" in 1–3 minutes.', mac=mac), 'success')
        elif result.get('adoptFailedType') == -2:
            flash(tr('{mac} needs its own login: enter the username and password you set on the access point, then try again.', mac=mac), 'warning')
        else:
            flash(tr('The access point did not accept (code {code}). Restart it and try again in 2 minutes.', code=code), 'danger')
    except omada.OmadaError as e:
        flash(str(e)[0].upper() + str(e)[1:], 'danger')
    return back


# ---------------------------------------------------------------------------
# WiFiDog: access points with a WiFiDog client (Ruijie RG-AP series, Reyee
# gateways and others) use SafeNet as their authentication server at
# /wifidog/<site token>/  (login/ auth/ ping/ portal/ gw_message.php).
# The access point redirects guests to login/, SafeNet sells or checks the code,
# sends the browser back to the access point with a one-time token, and the
# access point asks auth/?stage=login|counters|logout, expecting "Auth: 1" or "Auth: 0".
# ---------------------------------------------------------------------------
WIFIDOG_PARAMS = ('gw_address', 'gw_port', 'gw_id', 'mac', 'ip', 'url')
WIFIDOG_MAX_SECONDS = 30 * 86400
# Where an access point's own address can be (local networks only)
WIFIDOG_LOCAL_NETS = [ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
                                                         '100.64.0.0/10', '169.254.0.0/16', 'fc00::/7', 'fe80::/10')]


def _wifidog_site(token):
    site = Site.query.filter_by(portal_token=(token or '')[:24]).first()
    if site is None or not site.wifidog_enabled:
        return None, None
    tenant = db.session.get(Tenant, site.tenant_id)
    if tenant is None or tenant_blocked(tenant):
        return None, None
    return site, tenant


def _wifidog_text(body):
    resp = make_response(body)
    resp.headers['Content-Type'] = 'text/plain; charset=utf-8'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _wifidog_mac(value):
    mac = re.sub(r'[^0-9A-Fa-f]', '', value or '').upper()
    return '-'.join(mac[i:i + 2] for i in range(0, 12, 2)) if len(mac) == 12 else ''


def _wifidog_guest(token):
    guest = session.get('wifidog') or {}
    return guest if guest.get('token') == token else {}


def _wifidog_back_to_gateway(guest, token):
    """URL on the access point that finishes the login (it then asks us auth/?stage=login)."""
    try:
        address = ipaddress.ip_address(guest.get('gw_address', ''))
        port = int(guest.get('gw_port') or 2060)
    except ValueError:
        return None
    if not any(address in net for net in WIFIDOG_LOCAL_NETS) or not 0 < port < 65536:
        return None                                   # never send guests to an arbitrary host
    host = f'[{address}]' if address.version == 6 else str(address)
    return f'http://{host}:{port}/wifidog/auth?token={token}'


def _wifidog_let_in(site, tenant, guest, username, password):
    """Check the code and create the one-time token. Returns (redirect URL, error)."""
    mac = _wifidog_mac(guest.get('mac'))
    ok, message, info = _gateway_authenticate(tenant, username, password, mac, site)
    _log_auth(username, ok)
    if not ok:
        db.session.commit()
        return None, message
    seconds = min(info['session_timeout'] or OMADA_DEFAULT_SECONDS, WIFIDOG_MAX_SECONDS)
    token = secrets.token_urlsafe(24)
    back = _wifidog_back_to_gateway(guest, token)
    if not back:
        db.session.rollback()
        return None, 'Please connect to the Wi-Fi again and open any website to get here.'
    db.session.add(WifidogSession(tenant_id=tenant.id, site_id=site.id, token=token, username=username[:64], mac=mac or None,
                                  ip=(guest.get('ip') or '')[:45] or None, gw_id=(guest.get('gw_id') or '')[:64] or None,
                                  expires_at=datetime.utcnow() + timedelta(seconds=seconds)))
    db.session.commit()
    session['wifidog_token'] = token
    return back, None


def _wifidog_still_allowed(ws, tenant):
    """Why a guest must now be cut off, or None."""
    now = datetime.utcnow()
    if now >= ws.expires_at:
        return 'Session-Timeout'
    if tenant_blocked(tenant):
        return 'Admin-Reset'
    voucher = Voucher.query.filter_by(code=ws.username, tenant_id=tenant.id).first()
    if voucher is not None:
        if voucher.status == 'disabled' or (voucher.expires_at and voucher.expires_at <= now):
            return 'Session-Timeout' if voucher.status != 'disabled' else 'Admin-Reset'
    else:
        user = RadUser.query.filter_by(username=ws.username, tenant_id=tenant.id).first()
        if user is None or not user.is_active or (user.expires_at and user.expires_at <= now):
            return 'Admin-Reset'
    if SessionKick.query.filter(SessionKick.tenant_id == tenant.id, SessionKick.username == ws.username,
                                SessionKick.created_at >= ws.created_at).first():
        return 'Admin-Reset'
    return None


def _wifidog_end(ws, cause):
    now = datetime.utcnow()
    ws.status, ws.ended_at = 'ended', now
    row = RadAcct.query.filter_by(acctuniqueid=ws.acct_uid).first() if ws.acct_uid else None
    if row is not None and row.acctstoptime is None:
        row.acctstoptime, row.acctterminatecause = now, cause
        row.acctsessiontime = int((now - row.acctstarttime).total_seconds())


def _wifidog_auth(site, tenant):
    """auth/?stage=login|counters|logout&ip=&mac=&token=&incoming=&outgoing=&gw_id="""
    stage = (request.args.get('stage') or '').lower()
    ws = WifidogSession.query.filter_by(token=(request.args.get('token') or '')[:48], site_id=site.id).first()
    if ws is None or ws.status == 'ended':
        return _wifidog_text('Auth: 0')
    now = datetime.utcnow()
    mac = _wifidog_mac(request.args.get('mac'))
    if mac and ws.mac and mac != ws.mac:
        log.info('wifidog token for %s used by %s: refused', ws.mac, mac)
        return _wifidog_text('Auth: 0')
    try:
        incoming = max(0, int(request.args.get('incoming') or 0))
        outgoing = max(0, int(request.args.get('outgoing') or 0))
    except ValueError:
        incoming = outgoing = 0
    ws.last_seen_at = now
    if stage == 'login':
        if ws.status != 'new' or _wifidog_still_allowed(ws, tenant):
            db.session.commit()
            return _wifidog_text('Auth: 0')
        ws.status, ws.mac = 'active', ws.mac or mac or None
        ws.ip = (request.args.get('ip') or ws.ip or '')[:45] or None
        ws.gw_id = (request.args.get('gw_id') or ws.gw_id or '')[:64] or None
        ws.acct_uid = hashlib.md5(f'wifidog:{site.id}:{ws.token}'.encode()).hexdigest()
        db.session.add(RadAcct(acctsessionid=ws.token[:32], acctuniqueid=ws.acct_uid, username=ws.username,
                               nasipaddress=(request.remote_addr or '')[:15], groupname='', acctterminatecause='',
                               calledstationid=f'wifidog-{site.id}', callingstationid=(ws.mac or '')[:50],
                               framedipaddress=(ws.ip or '')[:15], nasporttype='Wireless-802.11',
                               acctstarttime=now, acctupdatetime=now, acctsessiontime=0,
                               acctinputoctets=0, acctoutputoctets=0))
        site.wifidog_seen_at = now
        db.session.commit()
        log.info('wifidog login %s mac=%s site=%s', ws.username, ws.mac, site.id)
        return _wifidog_text('Auth: 1')
    if ws.status != 'active':
        return _wifidog_text('Auth: 0')
    ws.incoming, ws.outgoing = max(ws.incoming or 0, incoming), max(ws.outgoing or 0, outgoing)
    row = RadAcct.query.filter_by(acctuniqueid=ws.acct_uid).first() if ws.acct_uid else None
    if row is not None:
        # WiFiDog "incoming" is what the guest downloaded; radacct output = to the user
        row.acctoutputoctets, row.acctinputoctets = ws.incoming, ws.outgoing
        row.acctupdatetime = now
        row.acctsessiontime = int((now - row.acctstarttime).total_seconds())
    site.wifidog_seen_at = now
    if stage == 'logout':
        _wifidog_end(ws, 'User-Request')
        db.session.commit()
        return _wifidog_text('Auth: 0')
    cause = _wifidog_still_allowed(ws, tenant)
    if cause:
        _wifidog_end(ws, cause)
        db.session.commit()
        log.info('wifidog cut off %s (%s)', ws.username, cause)
        return _wifidog_text('Auth: 0')
    db.session.commit()
    return _wifidog_text('Auth: 1')


@app.route('/wifidog/<token>/', defaults={'rest': ''}, methods=['GET', 'POST'])
@app.route('/wifidog/<token>/<path:rest>', methods=['GET', 'POST'])
def wifidog(token, rest):
    """Everything the access point calls. Paths are matched loosely because firmwares differ
    in how they join the server path and the WiFiDog endpoint names."""
    parts = [p for p in rest.lower().split('/') if p]
    log.info('wifidog %s /%s %s', token[:6], rest, {k: v for k, v in request.args.items() if k != 'token'})
    site, tenant = _wifidog_site(token)
    _site_seen(site.id if site is not None else None)
    if 'ping' in parts:
        if site is not None:
            site.wifidog_seen_at = datetime.utcnow()
            site.wifidog_gw_id = (request.args.get('gw_id') or site.wifidog_gw_id or '')[:64] or None
            db.session.commit()
        return _wifidog_text('Pong')
    if site is None:
        return _wifidog_text('Auth: 0') if (request.args.get('stage') or 'auth' in parts) else ('', 404)
    if request.args.get('stage') or 'auth' in parts:
        return _wifidog_auth(site, tenant)
    public = Config.PUBLIC_URL.rstrip('/')
    if request.host.endswith(':5001') and public.startswith('https://'):
        # Access points reach us over plain HTTP; guests' browsers continue on HTTPS
        qs = request.query_string.decode('latin-1')
        return redirect(f"{public}/wifidog/{token}/{rest}" + (f'?{qs}' if qs else ''))
    base = f'/wifidog/{site.portal_token}/guest'
    if 'portal' in parts:
        ws = WifidogSession.query.filter_by(token=session.get('wifidog_token') or '-', site_id=site.id).first()
        if ws is not None and ws.status != 'ended':
            guest = _wifidog_guest(site.portal_token)
            return _hotspot_page(site, tenant, base, view='status', user=ws.username,
                                 remaining=max(0, int((ws.expires_at - datetime.utcnow()).total_seconds())),
                                 new_code=session.pop('wifidog_new_code', None), dst=guest.get('url', ''))
        return redirect(base)
    if any(p.startswith('gw_message') for p in parts):
        message = {'denied': 'Your session has ended. Log in again or buy a package.',
                   'activate': 'Please log in to continue.',
                   'failed_validation': 'Your code could not be confirmed. Please try again.'}.get(
            (request.args.get('message') or '').lower(), 'Please log in to continue.')
        return _hotspot_page(site, tenant, base, error=message)
    # login/ (or the bare server path): the access point sends a new guest here
    if request.args.get('gw_address') or request.args.get('mac'):
        session['wifidog'] = {'token': site.portal_token, **{k: (request.args.get(k) or '')[:500] for k in WIFIDOG_PARAMS}}
        site.wifidog_seen_at = datetime.utcnow()
        site.wifidog_gw_id = (request.args.get('gw_id') or site.wifidog_gw_id or '')[:64] or None
        db.session.commit()
        code = _returning_code(tenant.id, request.args.get('mac'), site)
        if code:
            back, error = _wifidog_let_in(site, tenant, _wifidog_guest(site.portal_token), code, code)
            if back:
                log.info('wifidog: %s back online with %s', request.args.get('mac'), code)
                return redirect(back)
    return _hotspot_page(site, tenant, base)


@app.route('/wifidog/<token>/guest')
def wifidog_guest_page(token):
    site, tenant = _wifidog_site(token)
    if site is None:
        abort(404)
    return _hotspot_page(site, tenant, f'/wifidog/{site.portal_token}/guest')


@app.route('/wifidog/<token>/guest/login', methods=['POST'])
def wifidog_login(token):
    site, tenant = _wifidog_site(token)
    if site is None:
        abort(404)
    base = f'/wifidog/{site.portal_token}/guest'
    guest = _wifidog_guest(site.portal_token)
    err = lambda m: _hotspot_page(site, tenant, base, error=m, tab='voucher')
    if not guest.get('gw_address'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    key, site_key = f"wd:{site.id}:{guest.get('mac')}", f'wd:{site.id}:{_client_ip()}'
    if _omada_too_many(key, 6) or _omada_too_many(site_key, 60):
        return err('Too many wrong attempts. Please wait a few minutes and try again.')
    username = (request.form.get('username') or '').strip()[:64]
    password = request.form.get('password') or ''
    if not username:
        username = password = re.sub(r'\s+', '', request.form.get('code') or '')[:32]
    if not username:
        return err('Enter your voucher code.')
    back, error = _wifidog_let_in(site, tenant, guest, username, password)
    if error:
        _omada_failures.setdefault(key, []).append(time.time())
        _omada_failures.setdefault(site_key, []).append(time.time())
        return err(error)
    return redirect(back)


@app.route('/wifidog/<token>/guest/trial', methods=['POST'])
def wifidog_trial(token):
    site, tenant = _wifidog_site(token)
    if site is None:
        abort(404)
    base = f'/wifidog/{site.portal_token}/guest'
    guest = _wifidog_guest(site.portal_token)
    problem = _guest_trial_problem(tenant, guest.get('mac') if guest.get('gw_address') else None, site)
    if problem:
        return _hotspot_page(site, tenant, base, error=problem, tab='buy')
    code = _guest_trial_code(tenant, site, guest['mac'])
    back, error = _wifidog_let_in(site, tenant, guest, code, code)
    if error:
        return _hotspot_page(site, tenant, base, error=error, tab='buy')
    return redirect(back)


@app.route('/wifidog/<token>/guest/buy', methods=['POST'])
def wifidog_buy(token):
    site, tenant = _wifidog_site(token)
    if site is None:
        abort(404)
    base = f'/wifidog/{site.portal_token}/guest'
    guest = _wifidog_guest(site.portal_token)
    err = lambda m: _hotspot_page(site, tenant, base, error=m, tab='buy')
    if not guest.get('gw_address'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    package = _site_packages(Package.query.filter_by(id=request.form.get('package_id', type=int), tenant_id=tenant.id,
                                                     is_active=True, show_on_portal=True), site.id).first()
    if not package:
        return err('Choose a package.')
    phone = request.form.get('phone', '')
    network = (request.form.get('network') or '')[:16] or None
    if payment_networks(tenant) and not network:
        return err('Choose your mobile-money network.')
    payment, error, _ = _start_purchase(tenant, site.id, package, phone, network, _wifidog_mac(guest.get('mac')),
                                        guest.get('ip'), f'wifidog-{site.id}', gift_phone=_gift_phone_field())
    if error:
        return err(error)
    session['wifidog_ref'] = payment.reference
    return redirect(f'{base}/buy/wait?ref={payment.reference}')


@app.route('/wifidog/<token>/guest/buy/wait')
def wifidog_wait(token):
    site, tenant = _wifidog_site(token)
    if site is None:
        abort(404)
    base = f'/wifidog/{site.portal_token}/guest'
    guest = _wifidog_guest(site.portal_token)
    ref = (request.args.get('ref') or '')[:20]
    if not guest.get('gw_address') or session.get('wifidog_ref') != ref:
        return redirect(base)
    payment = _refresh_payment(ref)
    if payment is None or payment.tenant_id != tenant.id:
        return redirect(base)
    if payment.status == 'paid' and payment.voucher and payment.gift_phone:
        session.pop('wifidog_ref', None)
        return _hotspot_page(site, tenant, base, view='gift', code=payment.voucher.code, friend=payment.gift_phone,
                             package=payment.package_name)
    if payment.status == 'paid' and payment.voucher:
        code = payment.voucher.code
        session.pop('wifidog_ref', None)
        back, error = _wifidog_let_in(site, tenant, guest, code, code)
        if error:
            return _hotspot_page(site, tenant, base, error=f'Payment received. Your voucher code is {code}. {error}', tab='voucher')
        session['wifidog_new_code'] = code
        return redirect(back)
    if payment.status in ('failed', 'review'):
        session.pop('wifidog_ref', None)
        return _hotspot_page(site, tenant, base, error=f"Payment not completed: {payment.message or 'The payment was not completed.'}", tab='buy')
    timed_out = (datetime.utcnow() - payment.created_at).total_seconds() > 120 and not request.args.get('again')
    return _hotspot_page(site, tenant, base, view='wait', ref=ref, timed_out=timed_out,
                         info={'amount': f'{payment.charged:.0f}', 'currency': payment.currency, 'phone': payment.phone,
                               'package': payment.package_name, 'gift_phone': payment.gift_phone or ''})


@app.route('/sites/<int:site_id>/wifidog', methods=['POST'])
@login_required
@role_required('admin')
def site_wifidog(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    site.wifidog_enabled = request.form.get('action') == 'enable'
    if site.wifidog_enabled and not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
    db.session.commit()
    flash(tr('Ruijie / WiFiDog access points switched on for "{site}".', site=site.name) if site.wifidog_enabled else
          tr('Ruijie / WiFiDog access points switched off for "{site}".', site=site.name), 'success')
    return redirect(url_for('sites_page'))


# ---------------------------------------------------------------------------
# RADIUS access points with an external login page: Grandstream GWN, Cambium, CoovaChilli (OpenWrt and others),
# MikroTik and Meraki send new guests to /hs/<portal_token> with their own parameters. SafeNet shows the login page
# (vouchers, buying, free trial), checks the code, then hands it back to the device, which asks SafeNet's RADIUS
# server. RADIUS comes from the site's public IP, which SafeNet learns from the guests opening the page.
# ---------------------------------------------------------------------------
HOTSPOT_KINDS = {'grandstream': 'Grandstream GWN', 'cambium': 'Cambium', 'coova': 'CoovaChilli',
                 'mikrotik': 'MikroTik', 'meraki': 'Meraki'}


def _hs_redirect(args):
    """(kind, guest) recognised from the device's redirect parameters, or (None, {})."""
    a = lambda k: (args.get(k) or '').strip()[:500]
    if a('link-login-only'):
        return 'mikrotik', {'login': a('link-login-only'), 'next': a('link-orig'), 'mac': a('mac'), 'ip': a('ip')}
    if a('ga_srvr') and a('ga_Qv'):
        return 'cambium', {'srvr': a('ga_srvr'), 'qv': a('ga_Qv'), 'mac': a('ga_cmac'), 'ap': a('ga_ap_mac'),
                           'next': a('ga_orig_url'), 'ssid': a('ga_ssid')}
    if a('uamip') and a('challenge'):
        return 'coova', {'uamip': a('uamip'), 'uamport': a('uamport') or '3990', 'challenge': a('challenge'),
                         'mac': a('mac'), 'ip': a('ip'), 'next': a('userurl')}
    if a('login_url') and 'continue_url' in args:
        return 'meraki', {'login': a('login_url'), 'next': a('continue_url'), 'mac': a('client_mac'), 'ip': a('client_ip')}
    if a('login_url') and a('client_mac'):
        return 'grandstream', {'login': a('login_url'), 'mac': a('client_mac'), 'ap': a('ap_mac'),
                               'next': a('orig_url'), 'ssid': a('ssid')}
    return None, {}


def _hs_local_host(host):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_link_local


def _hs_handoff(guest, username, password):
    """(method, url, fields) that log the guest in on the device, or None when its address isn't a local device
    (never send a code to an arbitrary site)."""
    kind, nxt = guest.get('kind'), guest.get('next', '')
    if kind in ('mikrotik', 'grandstream', 'meraki') and not _is_gateway_url(guest.get('login', '')):
        return None
    if kind == 'mikrotik':           # the hotspot login accepts GET, which avoids the browser's https-to-http form warning
        return 'get', guest['login'], {'username': username, 'password': password, 'dst': nxt}
    if kind == 'grandstream':
        return 'get', guest['login'], {'username': username, 'password': password, 'redirect': nxt}
    if kind == 'meraki':
        return 'post', guest['login'], {'username': username, 'password': password, 'success_url': nxt}
    if kind == 'cambium':
        if not _hs_local_host(guest.get('srvr', '')):
            return None
        return 'post', f"http://{guest['srvr']}:880/cgi-bin/hotspot_login.cgi?ga_Qv={quote(guest.get('qv', ''), safe='')}", {
            'ga_user': username, 'ga_pass': password, 'ga_Qv': guest.get('qv', ''), 'ga_cmac': guest.get('mac', ''),
            'ga_ap_mac': guest.get('ap', ''), 'ga_orig_url': nxt}
    if kind == 'coova':
        challenge = guest.get('challenge', '')
        if not _hs_local_host(guest.get('uamip', '')) or not re.fullmatch(r'[0-9a-fA-F]{32}', challenge) \
                or not str(guest.get('uamport', '')).isdigit():
            return None
        # CHAP with the device's challenge (CoovaChilli's uamsecret left empty)
        response = hashlib.md5(b'\0' + password.encode() + bytes.fromhex(challenge)).hexdigest()
        return 'get', f"http://{guest['uamip']}:{int(guest['uamport'])}/logon", {
            'username': username, 'response': response, 'userurl': nxt}
    return None


def _hs_go(method, url, fields):
    """Send the guest's browser to the device with the code."""
    if method == 'get':
        return redirect(url + ('&' if '?' in url else '?') + urlencode(fields))
    inputs = ''.join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v or "")}">' for k, v in fields.items())
    page = (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>SafeNet</title></head><body style="font-family:system-ui,sans-serif;text-align:center;padding:3rem 1rem">'
            f'<form id="f" method="post" action="{html.escape(url)}">{inputs}'
            f'<p>Connecting…</p><button type="submit" style="padding:.7rem 1.4rem;font-size:1rem">Continue</button></form>'
            f'<script>document.getElementById("f").submit()</script></body></html>')
    resp = make_response(page)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _hs_site(token):
    site = Site.query.filter_by(portal_token=token, hotspot_enabled=True).first() if token else None
    if site is None:
        abort(404)
    return site, db.session.get(Tenant, site.tenant_id)


def _hs_guest(token):
    guest = session.get('hs') or {}
    return guest if guest.get('token') == token else {}


def _tenant_radius_secret(tenant):
    if not tenant.radius_secret:
        tenant.radius_secret = secrets.token_urlsafe(18)[:20]
    return tenant.radius_secret


def _hs_learn_ip(site, tenant):
    """Register the site's public IP (where its guests, and so its access points' RADIUS, come from) as a RADIUS
    client with the business's secret. FreeRADIUS picks it up on the next request (dynamic clients)."""
    try:
        ip = ipaddress.ip_address(_client_ip())
    except ValueError:
        return
    if not ip.is_global:
        return
    ip = str(ip)
    mine = Nas.query.filter_by(site_id=site.id, vendor='hotspot').first()
    if mine is not None and mine.nasname == ip:
        site.hotspot_ip, site.hotspot_problem = ip, None
        return
    other = Nas.query.filter_by(nasname=ip).first()
    if other is not None and other.tenant_id != tenant.id:
        site.hotspot_problem = 'shared'
        log.warning('hotspot: site %s public IP %s is a RADIUS client of tenant %s', site.id, ip, other.tenant_id)
        return
    if other is not None and other.vendor != 'hotspot':
        site.hotspot_problem = f'nas:{other.shortname}'[:200]
        return
    if other is not None:            # another site of this business on the same internet line: that client serves both
        other.site_id = None         # (so codes for either site are accepted there)
        if mine is not None:
            db.session.delete(mine)
    elif mine is not None:
        mine.nasname, mine.secret = ip, _tenant_radius_secret(tenant)
    else:
        db.session.add(Nas(tenant_id=tenant.id, site_id=site.id, nasname=ip, shortname=f'hotspot-{site.id}'[:32],
                           type='other', secret=_tenant_radius_secret(tenant), vendor='hotspot',
                           description=f'Hotspot access points at {site.name}'[:200]))
    if site.hotspot_ip != ip:
        log.info('hotspot: site %s now on public IP %s (was %s)', site.id, ip, site.hotspot_ip)
    site.hotspot_ip, site.hotspot_problem = ip, None


def _hs_let_in(site, tenant, guest, username, password):
    """Check the code; (response sending the guest to the device, None) or (None, error)."""
    ok, message, _info = _gateway_authenticate(tenant, username, password, _wifidog_mac(guest.get('mac')), site)
    _log_auth(username, ok)
    if not ok:
        db.session.commit()
        return None, message
    target = _hs_handoff(guest, username, password)
    if target is None:
        db.session.rollback()
        return None, 'Please connect to the Wi-Fi again and open any website to get here.'
    db.session.commit()
    return _hs_go(*target), None


@app.route('/hs/<token>')
def hotspot_portal(token):
    """Where the access point sends a new guest (its external login page / splash page URL)."""
    site, tenant = _hs_site(token)
    base = f'/hs/{site.portal_token}'
    kind, guest = _hs_redirect(request.args)
    if kind:
        session['hs'] = {'token': site.portal_token, 'kind': kind, **guest}
        site.hotspot_kind, site.hotspot_seen_at = kind, datetime.utcnow()
        _hs_learn_ip(site, tenant)
        db.session.commit()
        code = _returning_code(tenant.id, guest.get('mac'), site)
        if code:
            resp, error = _hs_let_in(site, tenant, session['hs'], code, code)
            if resp is not None:
                log.info('hotspot: %s back online with %s', guest.get('mac'), code)
                return resp
    elif request.args and not request.args.get('lang'):
        # A device SafeNet doesn't know yet: keep what it sent so support can add it
        log.warning('hotspot: unrecognised redirect at site %s: %s', site.id, dict(request.args))
        site.hotspot_unknown = request.query_string.decode('latin-1')[:500]
        db.session.commit()
    return _hotspot_page(site, tenant, base)


@app.route('/hs/<token>/login', methods=['POST'])
def hotspot_login(token):
    site, tenant = _hs_site(token)
    base = f'/hs/{site.portal_token}'
    guest = _hs_guest(site.portal_token)
    err = lambda m: _hotspot_page(site, tenant, base, error=m, tab='voucher')
    if not guest.get('kind'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    key, site_key = f"hs:{site.id}:{guest.get('mac')}", f'hs:{site.id}:{_client_ip()}'
    if _omada_too_many(key, 6) or _omada_too_many(site_key, 60):
        return err('Too many wrong attempts. Please wait a few minutes and try again.')
    username = (request.form.get('username') or '').strip()[:64]
    password = request.form.get('password') or ''
    if not username:
        username = password = re.sub(r'\s+', '', request.form.get('code') or '')[:32]
    if not username:
        return err('Enter your voucher code.')
    resp, error = _hs_let_in(site, tenant, guest, username, password)
    if error:
        _omada_failures.setdefault(key, []).append(time.time())
        _omada_failures.setdefault(site_key, []).append(time.time())
        return err(error)
    return resp


@app.route('/hs/<token>/trial', methods=['POST'])
def hotspot_trial(token):
    site, tenant = _hs_site(token)
    base = f'/hs/{site.portal_token}'
    guest = _hs_guest(site.portal_token)
    problem = _guest_trial_problem(tenant, guest.get('mac') if guest.get('kind') else None, site)
    if problem:
        return _hotspot_page(site, tenant, base, error=problem, tab='buy')
    code = _guest_trial_code(tenant, site, guest['mac'])
    resp, error = _hs_let_in(site, tenant, guest, code, code)
    if error:
        return _hotspot_page(site, tenant, base, error=error, tab='buy')
    return resp


@app.route('/hs/<token>/buy', methods=['POST'])
def hotspot_buy(token):
    site, tenant = _hs_site(token)
    base = f'/hs/{site.portal_token}'
    guest = _hs_guest(site.portal_token)
    err = lambda m: _hotspot_page(site, tenant, base, error=m, tab='buy')
    if not guest.get('kind'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    package = _site_packages(Package.query.filter_by(id=request.form.get('package_id', type=int), tenant_id=tenant.id,
                                                     is_active=True, show_on_portal=True), site.id).first()
    if not package:
        return err('Choose a package.')
    phone = request.form.get('phone', '')
    network = (request.form.get('network') or '')[:16] or None
    if payment_networks(tenant) and not network:
        return err('Choose your mobile-money network.')
    payment, error, _ = _start_purchase(tenant, site.id, package, phone, network, _wifidog_mac(guest.get('mac')),
                                        guest.get('ip'), f'hotspot-{site.id}', gift_phone=_gift_phone_field())
    if error:
        return err(error)
    session['hs_ref'] = payment.reference
    return redirect(f'{base}/buy/wait?ref={payment.reference}')


@app.route('/hs/<token>/buy/wait')
def hotspot_wait(token):
    site, tenant = _hs_site(token)
    base = f'/hs/{site.portal_token}'
    guest = _hs_guest(site.portal_token)
    ref = (request.args.get('ref') or '')[:20]
    if not guest.get('kind') or session.get('hs_ref') != ref:
        return redirect(base)
    payment = _refresh_payment(ref)
    if payment is None or payment.tenant_id != tenant.id:
        return redirect(base)
    if payment.status == 'paid' and payment.voucher and payment.gift_phone:
        session.pop('hs_ref', None)
        return _hotspot_page(site, tenant, base, view='gift', code=payment.voucher.code, friend=payment.gift_phone,
                             package=payment.package_name)
    if payment.status == 'paid' and payment.voucher:
        code = payment.voucher.code
        session.pop('hs_ref', None)
        if Config.PLAY_STORE_URL and _is_android():     # once online, the device sends the phone to the app on Google Play
            guest = {**guest, 'next': Config.PLAY_STORE_URL}
        resp, error = _hs_let_in(site, tenant, guest, code, code)
        if error:
            return _hotspot_page(site, tenant, base, error=f'Payment received. Your voucher code is {code}. {error}', tab='voucher')
        return resp
    if payment.status in ('failed', 'review'):
        session.pop('hs_ref', None)
        return _hotspot_page(site, tenant, base, error=f"Payment not completed: {payment.message or 'The payment was not completed.'}", tab='buy')
    timed_out = (datetime.utcnow() - payment.created_at).total_seconds() > 120 and not request.args.get('again')
    return _hotspot_page(site, tenant, base, view='wait', ref=ref, timed_out=timed_out,
                         info={'amount': f'{payment.charged:.0f}', 'currency': payment.currency, 'phone': payment.phone,
                               'package': payment.package_name, 'gift_phone': payment.gift_phone or ''})


@app.route('/sites/<int:site_id>/hotspot', methods=['POST'])
@login_required
@role_required('admin')
def site_hotspot(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    tenant = db.session.get(Tenant, site.tenant_id)
    action = request.form.get('action')
    if action == 'enable':
        site.hotspot_enabled = True
        if not site.portal_token:
            site.portal_token = secrets.token_urlsafe(12)[:16]
        _tenant_radius_secret(tenant)
        flash(tr('RADIUS access points switched on for "{site}".', site=site.name), 'success')
    elif action == 'disable':
        site.hotspot_enabled = False
        Nas.query.filter_by(site_id=site.id, vendor='hotspot').delete()
        site.hotspot_ip = site.hotspot_problem = None
        flash(tr('RADIUS access points switched off for "{site}".', site=site.name), 'success')
    elif action == 'new-secret':
        tenant.radius_secret = None
        secret = _tenant_radius_secret(tenant)
        Nas.query.filter_by(tenant_id=tenant.id, vendor='hotspot').update({'secret': secret}, synchronize_session=False)
        flash(tr('New RADIUS secret made. Enter it on every access point of this business.'), 'success')
    db.session.commit()
    return redirect(url_for('sites_page', open=f'hotspot-{site.id}'))


# ---------------------------------------------------------------------------
# UniFi: the controller's guest portal ("External portal server" = SafeNet) sends guests to
# http://<portal host>/guest/s/<controller site>/?ap=..&id=<phone>&url=..&ssid=.. SafeNet shows the login page at
# /unifi/<portal_token>, checks the code and asks the controller to let the phone online (authorize-guest).
# Data usage is read from the controller every minute; when the time is up the phone is sent back to the login page.
# Controller: SafeNet's own (hosted) or the business's own (Cloud Key, UDM, a PC on the internet).
# ---------------------------------------------------------------------------
UNIFI_SYNC_SECONDS = 60
UNIFI_GONE_MINUTES = 10
_unifi_clients = {}


def _unifi_hosted_available():
    return bool(Config.UNIFI_HOSTED_URL and Config.UNIFI_HOSTED_USER and Config.UNIFI_HOSTED_PASSWORD)


def _unifi_portal_ip():
    """UniFi's external portal server is an IP address: SafeNet's (guests arrive at http://<ip>/guest/s/...)."""
    if Config.UNIFI_PORTAL_IP:
        return Config.UNIFI_PORTAL_IP
    try:
        return socket.gethostbyname(Config.UNIFI_PORTAL_HOST)
    except (OSError, UnicodeError):
        return None


def _unifi_controller(site):
    """One client per controller login, so its session is reused."""
    if site.unifi_hosted:
        if not _unifi_hosted_available():
            raise unifi.UnifiError("SafeNet's UniFi controller is not set up on this server")
        key = (Config.UNIFI_HOSTED_URL, Config.UNIFI_HOSTED_USER, Config.UNIFI_HOSTED_PASSWORD, False, False)
    else:
        key = (site.unifi_url, site.unifi_user, secretbox.decrypt(site.unifi_password_enc), bool(site.unifi_verify_tls), True)
    if key not in _unifi_clients:
        _unifi_clients[key] = unifi.Controller(key[0], key[1], key[2], verify_tls=key[3], public_only=key[4])
    return _unifi_clients[key]


def _unifi_site_desc(site, tenant):
    many = Site.query.filter_by(tenant_id=tenant.id).count() > 1
    return (f'{tenant.name} - {site.name}' if many else tenant.name)[:60] + f' #{site.id}'


def _unifi_find_site(name, ap_mac):
    """The SafeNet site a UniFi guest belongs to, from the controller site in the link and the access point.
    Hosted controller sites are unique; a business's own controller is often "default", so the access point
    tells those apart (SafeNet keeps each site's access points, read from its controller)."""
    name = (name or '')[:64]
    found = [x for x in Site.query.filter_by(unifi_site=name).all() if x.unifi_ready]
    hosted = [x for x in found if x.unifi_hosted]
    if hosted:
        return hosted[0]
    if len(found) == 1:
        return found[0]
    ap = unifi.mac(ap_mac)
    if not ap:
        return None
    for x in found:
        if ap in (x.unifi_aps or '').split(','):
            return x
    for x in found:                     # a new access point: ask each candidate's controller (few, and only once)
        try:
            macs = [unifi.mac(d.get('mac')) for d in _unifi_controller(x).devices(x.unifi_site)]
        except unifi.UnifiError as e:
            log.warning('unifi: site %s: could not read access points: %s', x.id, e)
            continue
        x.unifi_aps = ','.join(m for m in macs if m)[:1000] or None
        db.session.commit()
        if ap in macs:
            return x
    return None


def _unifi_site(token):
    site = Site.query.filter_by(portal_token=token[:24]).first() if token else None
    if site is None or not site.unifi_ready:
        abort(404)
    tenant = db.session.get(Tenant, site.tenant_id)
    if tenant is None or tenant_blocked(tenant):
        abort(404)
    return site, tenant


def _unifi_guest(token):
    guest = session.get('unifi') or {}
    return guest if guest.get('token') == token else {}


def _unifi_page(site, tenant, **kw):
    return _hotspot_page(site, tenant, f'/unifi/{site.portal_token}', **kw)


def _unifi_let_in(site, tenant, guest, username, password):
    """Check the code, then ask the controller to let the phone online. Returns (info, error)."""
    mac = guest.get('id', '')
    if not unifi.mac(mac):
        return None, 'Please connect to the Wi-Fi again and open any website to get here.'
    ok, message, info = _gateway_authenticate(tenant, username, password, mac, site)
    _log_auth(username, ok)
    if not ok:
        db.session.commit()
        return None, message
    seconds = info['session_timeout'] or OMADA_DEFAULT_SECONDS
    try:
        _unifi_controller(site).authorize(site.unifi_site, mac, -(-seconds // 60), ap_mac=guest.get('ap'),
                                          up_kbps=ruijie.kbps(info.get('upload') or '') or None,
                                          down_kbps=ruijie.kbps(info.get('download') or '') or None)
    except unifi.UnifiError as e:
        db.session.rollback()
        log.warning('unifi authorize for site %s failed: %s', site.id, e)
        site.unifi_error = safetext.clean(str(e))[:255]
        db.session.commit()
        return None, "Your code is fine, but the Wi-Fi didn't accept the login. Please try again in a minute."
    now = datetime.utcnow()
    sid = secrets.token_hex(8)
    db.session.add(RadAcct(acctsessionid=sid, acctuniqueid=hashlib.md5(f'unifi:{site.id}:{sid}'.encode()).hexdigest(),
                           username=username[:64], nasipaddress=(_client_ip() or '')[:15], groupname='',
                           acctterminatecause='', calledstationid=f'unifi-{site.id}',
                           callingstationid=unifi.mac(mac).upper().replace(':', '-'), framedipaddress='',
                           nasporttype='Wireless-802.11', acctstarttime=now, acctupdatetime=now, acctsessiontime=0,
                           acctinputoctets=0, acctoutputoctets=0))
    site.unifi_checked_at, site.unifi_error = now, None
    db.session.commit()
    return {'seconds': seconds, 'user': username}, None


@app.route('/guest/s/<name>/')
@app.route('/guest/s/<name>/<path:rest>')
def unifi_guest_redirect(name, rest=''):
    """Where the UniFi controller sends a new guest (its fixed external portal path)."""
    public = urlparse(Config.PUBLIC_URL)
    if public.hostname and request.host.split(':')[0] != public.hostname:
        # UniFi only takes an IP, so guests arrive at http://<ip>/guest/s/...: continue on SafeNet's own address
        # (HTTPS, where the login session cookie works)
        return redirect(Config.PUBLIC_URL + request.full_path.rstrip('?'))
    site = _unifi_find_site(name, request.args.get('ap'))
    if site is None:
        log.warning('unifi: no SafeNet site for controller site %r, access point %r', name[:64], request.args.get('ap'))
        abort(404)
    session['unifi'] = {'token': site.portal_token, **{k: (request.args.get(k) or '')[:500] for k in ('ap', 'id', 'url', 'ssid', 't')}}
    ap = unifi.mac(request.args.get('ap'))
    if ap and ap not in (site.unifi_aps or '').split(','):
        site.unifi_aps = ','.join(x for x in [*(site.unifi_aps or '').split(','), ap] if x)[-1000:]
        db.session.commit()
    return redirect(url_for('unifi_portal', token=site.portal_token))


@app.route('/unifi/<token>')
def unifi_portal(token):
    site, tenant = _unifi_site(token)
    guest = _unifi_guest(site.portal_token)
    if guest.get('id') and not request.args.get('lang'):
        code = _returning_code(tenant.id, guest['id'], site)
        if code:
            info, error = _unifi_let_in(site, tenant, guest, code, code)
            if not error:
                log.info('unifi: %s back online with %s', guest['id'], code)
                return _unifi_page(site, tenant, view='status', user=code, remaining=info['seconds'], dst=guest.get('url', ''))
    return _unifi_page(site, tenant)


@app.route('/unifi/<token>/login', methods=['POST'])
def unifi_login(token):
    site, tenant = _unifi_site(token)
    guest = _unifi_guest(site.portal_token)
    err = lambda m: _unifi_page(site, tenant, error=m, tab='voucher')
    if not guest.get('id'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    key, site_key = f"unifi:{site.id}:{guest['id']}", f'unifi:{site.id}:{_client_ip()}'
    if _omada_too_many(key, 6) or _omada_too_many(site_key, 60):
        return err('Too many wrong attempts. Please wait a few minutes and try again.')
    username = (request.form.get('username') or '').strip()[:64]
    password = request.form.get('password') or ''
    if not username:
        username = password = re.sub(r'\s+', '', request.form.get('code') or '')[:32]
    if not username:
        return err('Enter your voucher code.')
    info, error = _unifi_let_in(site, tenant, guest, username, password)
    if error:
        _omada_failures.setdefault(key, []).append(time.time())
        _omada_failures.setdefault(site_key, []).append(time.time())
        return err(error)
    return _unifi_page(site, tenant, view='status', user=info['user'], remaining=info['seconds'], dst=guest.get('url', ''))


@app.route('/unifi/<token>/trial', methods=['POST'])
def unifi_trial(token):
    site, tenant = _unifi_site(token)
    guest = _unifi_guest(site.portal_token)
    problem = _guest_trial_problem(tenant, guest.get('id'), site)
    if problem:
        return _unifi_page(site, tenant, error=problem, tab='buy')
    code = _guest_trial_code(tenant, site, guest['id'])
    info, error = _unifi_let_in(site, tenant, guest, code, code)
    if error:
        return _unifi_page(site, tenant, error=error, tab='buy')
    return _unifi_page(site, tenant, view='status', user=info['user'], remaining=info['seconds'], dst=guest.get('url', ''))


@app.route('/unifi/<token>/buy', methods=['POST'])
def unifi_buy(token):
    site, tenant = _unifi_site(token)
    guest = _unifi_guest(site.portal_token)
    err = lambda m: _unifi_page(site, tenant, error=m, tab='buy')
    if not guest.get('id'):
        return err('Please connect to the Wi-Fi again and open any website to get here.')
    if not request.form.get('agree'):
        return err('Please accept the terms of use to continue.')
    package = _site_packages(Package.query.filter_by(id=request.form.get('package_id', type=int), tenant_id=tenant.id,
                                                     is_active=True, show_on_portal=True), site.id).first()
    if not package:
        return err('Choose a package.')
    phone = request.form.get('phone', '')
    network = (request.form.get('network') or '')[:16] or None
    if payment_networks(tenant) and not network:
        return err('Choose your mobile-money network.')
    payment, error, _ = _start_purchase(tenant, site.id, package, phone, network, _wifidog_mac(guest.get('id')),
                                        None, f'unifi-{site.id}', gift_phone=_gift_phone_field())
    if error:
        return err(error)
    session['unifi_ref'] = payment.reference
    return redirect(url_for('unifi_wait', token=site.portal_token, ref=payment.reference))


@app.route('/unifi/<token>/buy/wait')
def unifi_wait(token):
    site, tenant = _unifi_site(token)
    guest = _unifi_guest(site.portal_token)
    ref = (request.args.get('ref') or '')[:20]
    if not guest.get('id') or session.get('unifi_ref') != ref:
        return redirect(url_for('unifi_portal', token=site.portal_token))
    payment = _refresh_payment(ref)
    if payment is None or payment.tenant_id != tenant.id:
        return redirect(url_for('unifi_portal', token=site.portal_token))
    if payment.status == 'paid' and payment.voucher and payment.gift_phone:
        session.pop('unifi_ref', None)
        return _unifi_page(site, tenant, view='gift', code=payment.voucher.code, friend=payment.gift_phone,
                           package=payment.package_name)
    if payment.status == 'paid' and payment.voucher:
        code = payment.voucher.code
        session.pop('unifi_ref', None)
        info, error = _unifi_let_in(site, tenant, guest, code, code)
        if error:
            return _unifi_page(site, tenant, error=f'Payment received. Your voucher code is {code}. {error}', tab='voucher')
        return _unifi_page(site, tenant, view='status', user=code, remaining=info['seconds'], new_code=code,
                           dst=guest.get('url', ''))
    if payment.status in ('failed', 'review'):
        session.pop('unifi_ref', None)
        return _unifi_page(site, tenant, error=f"Payment not completed: {payment.message or 'The payment was not completed.'}", tab='buy')
    timed_out = (datetime.utcnow() - payment.created_at).total_seconds() > 120 and not request.args.get('again')
    return _unifi_page(site, tenant, view='wait', ref=ref, timed_out=timed_out,
                       info={'amount': f'{payment.charged:.0f}', 'currency': payment.currency, 'phone': payment.phone,
                             'package': payment.package_name, 'gift_phone': payment.gift_phone or ''})


def _unifi_unauth_async(site, mac):
    if not (site and site.unifi_ready and mac):
        return
    api, name = _unifi_controller(site), site.unifi_site

    def run():
        try:
            api.unauthorize(name, mac)
            log.info('unifi unauthorize %s at %s', mac, name)
        except unifi.UnifiError as e:
            log.warning('unifi unauthorize %s failed: %s', mac, e)
    threading.Thread(target=run, daemon=True).start()


def _unifi_sync_site(site, api=None, now=None):
    """Copy each UniFi guest's data usage from the controller into their session, close sessions of phones that
    left, and send phones whose time is up (or whose code was disabled) back to the login page. Commits."""
    now = now or datetime.utcnow()
    api = api or _unifi_controller(site)
    seen = {}
    aps = set(x for x in (site.unifi_aps or '').split(',') if x)
    for c in api.clients(site.unifi_site):
        m = unifi.mac(c.get('mac'))
        if m:
            seen[m.upper().replace(':', '-')] = c
        if unifi.mac(c.get('ap_mac')):
            aps.add(unifi.mac(c.get('ap_mac')))
    site.unifi_aps = ','.join(sorted(aps))[:1000] or None
    station = f'unifi-{site.id}'
    rows = RadAcct.query.filter(RadAcct.calledstationid == station, RadAcct.acctstoptime.is_(None)).all()
    for row in list(rows):
        voucher = Voucher.query.filter_by(tenant_id=site.tenant_id, code=row.username).first()
        account = None if voucher else RadUser.query.filter_by(tenant_id=site.tenant_id, username=row.username).first()
        ended = (voucher is not None and voucher.state in ('expired', 'disabled')) or \
                (account is not None and (not account.is_active or (account.expires_at and account.expires_at <= now)))
        if ended:
            row.acctstoptime = now
            row.acctterminatecause = 'Session-Timeout' if voucher is not None and voucher.state == 'expired' else 'Admin-Reset'
            rows.remove(row)
            if (row.callingstationid or '').upper() in seen:
                try:
                    api.unauthorize(site.unifi_site, row.callingstationid)
                    log.info('unifi: site %s: cut off %s (%s)', site.id, row.callingstationid, row.username)
                except unifi.UnifiError as e:
                    log.warning('unifi: site %s: could not cut off %s: %s', site.id, row.callingstationid, e)
    counters = {c.radacct_id: c for c in OmadaCounter.query.filter(OmadaCounter.radacct_id.in_([r.radacctid for r in rows]))} if rows else {}
    for row in rows:
        c = seen.get((row.callingstationid or '').upper())
        if c is None:
            last_seen = row.acctupdatetime or row.acctstarttime or now
            if (now - last_seen).total_seconds() > UNIFI_GONE_MINUTES * 60:
                row.acctstoptime, row.acctterminatecause = last_seen, 'Lost-Carrier'
            continue
        down, up = int(c.get('tx_bytes') or 0), int(c.get('rx_bytes') or 0)       # tx: sent to the phone
        last = counters.get(row.radacctid)          # (the Omada counter table keeps the controller's last reading)
        if last is None:
            last = OmadaCounter(radacct_id=row.radacctid, down=0, up=0)
            db.session.add(last)
        row.acctoutputoctets = (row.acctoutputoctets or 0) + (down - last.down if down >= last.down else down)
        row.acctinputoctets = (row.acctinputoctets or 0) + (up - last.up if up >= last.up else up)
        last.down, last.up = down, up
        row.acctupdatetime = now
        row.acctsessiontime = int((now - row.acctstarttime).total_seconds()) if row.acctstarttime else row.acctsessiontime
        if c.get('ip'):
            row.framedipaddress = str(c['ip'])[:15]
    db.session.commit()
    return len(rows)


def _unifi_sync_due():
    """Sync every UniFi site, at most once a minute across all web workers."""
    cutoff = datetime.utcnow() - timedelta(seconds=UNIFI_SYNC_SECONDS)
    for (sid,) in db.session.query(Site.id).filter(Site.unifi_site.isnot(None), Site.portal_token.isnot(None)).all():
        claimed = Site.query.filter(Site.id == sid, or_(Site.unifi_synced_at.is_(None), Site.unifi_synced_at < cutoff)) \
            .update({'unifi_synced_at': datetime.utcnow()}, synchronize_session=False)
        db.session.commit()
        if not claimed:
            continue
        site = db.session.get(Site, sid)
        if site is None or not site.unifi_ready:
            continue
        try:
            _unifi_sync_site(site)
            Site.query.filter_by(id=sid).update({'unifi_checked_at': datetime.utcnow(), 'unifi_error': None})
            db.session.commit()
        except Exception as e:              # the controller may be restarting: try again next minute
            db.session.rollback()
            log.warning('unifi sync for site %s failed: %s', sid, e)
            Site.query.filter_by(id=sid).update({'unifi_error': safetext.clean(f'Reading guests from the controller failed: {e}')[:255]})
            db.session.commit()


def _unifi_sync_loop():
    while True:
        time.sleep(UNIFI_SYNC_SECONDS)
        try:
            with app.app_context():
                _unifi_sync_due()
        except Exception:
            log.exception('unifi sync failed')


@app.route('/sites/<int:site_id>/unifi', methods=['POST'])
@login_required
@role_required('admin')
def site_unifi(site_id):
    """hosted: SafeNet makes a site on its controller (and the guest Wi-Fi and portal); own: the business's
    controller; adopt: access points that contacted SafeNet's controller; remove."""
    _check_csrf()
    site = owned_or_404(Site, site_id)
    tenant = db.session.get(Tenant, site.tenant_id)
    action = request.form.get('action')
    back = redirect(url_for('sites_page', open=f'unifi-{site.id}'))
    if action == 'remove':
        site.unifi_hosted, site.unifi_url, site.unifi_user, site.unifi_password_enc = False, None, None, None
        site.unifi_site = site.unifi_ssid = site.unifi_aps = site.unifi_error = None
        db.session.commit()
        flash(tr('UniFi removed from "{site}".', site=site.name), 'success')
        return back
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
    if action == 'hosted':
        if not _unifi_hosted_available():
            flash(tr("SafeNet's UniFi controller isn't available yet. Use your own controller, or try again later."), 'danger')
            return back
        wifi = (request.form.get('wifi_name') or '').strip()[:32] or f'{tenant.name} WiFi'[:32]
        site.unifi_hosted, site.unifi_url, site.unifi_user, site.unifi_password_enc = True, None, None, None
        try:
            api = _unifi_controller(site)
            site.unifi_site = site.unifi_site or api.create_site(_unifi_site_desc(site, tenant))
            api.ensure_wlan(site.unifi_site, wifi)
            ip = _unifi_portal_ip()
            if not ip:
                raise unifi.UnifiError(f"can't find the IP address of {Config.UNIFI_PORTAL_HOST}")
            api.ensure_portal(site.unifi_site, ip, [ip])
            site.unifi_ssid, site.unifi_error, site.unifi_checked_at = wifi, None, datetime.utcnow()
            flash(tr('UniFi is ready at "{site}". Point your access points at SafeNet, then add them below.', site=site.name), 'success')
        except unifi.UnifiError as e:
            site.unifi_error = safetext.clean(str(e))[:255]
            flash(tr('UniFi setup did not finish: {error}', error=site.unifi_error), 'danger')
        db.session.commit()
        return back
    if action == 'own':
        url = (request.form.get('unifi_url') or '').strip().rstrip('/')[:255]
        user = (request.form.get('unifi_user') or '').strip()[:64]
        password = request.form.get('unifi_password') or ''
        name = (request.form.get('unifi_site') or 'default').strip()[:64] or 'default'
        problem = omada.public_address_problem(url)
        if problem or not user or not (password or site.unifi_password_enc):
            flash(tr('Enter the controller address, username and password.') if not problem else tr('UniFi controller: {error}', error=problem), 'danger')
            return back
        site.unifi_hosted, site.unifi_url, site.unifi_user, site.unifi_site = False, url, user, name
        if password:
            site.unifi_password_enc = secretbox.encrypt(password)
        site.unifi_verify_tls = request.form.get('unifi_verify_tls') == '1'
        try:
            api = _unifi_controller(site)
            api.check(name)
            site.unifi_aps = ','.join(m for m in (unifi.mac(d.get('mac')) for d in api.devices(name)) if m)[:1000] or None
            site.unifi_error, site.unifi_checked_at = None, datetime.utcnow()
            flash(tr('Connected to your UniFi controller.'), 'success')
        except unifi.UnifiError as e:
            site.unifi_error = safetext.clean(str(e))[:255]
            flash(tr('UniFi controller: {error}', error=site.unifi_error), 'danger')
        db.session.commit()
        return back
    if action == 'adopt' and site.unifi_hosted and site.unifi_site:
        macs = [m for m in (unifi.mac(x) for x in re.split(r'[\s,;]+', request.form.get('macs') or '')) if m][:20]
        if not macs:
            flash(tr('Enter the MAC address from the label of each access point.'), 'danger')
            return back
        done, failed = [], []
        api = _unifi_controller(site)
        for m in macs:
            try:
                api.adopt(site.unifi_site, m)
                done.append(m)
            except unifi.UnifiError as e:
                failed.append(f'{m} ({e})')
        site.unifi_aps = ','.join(sorted(set([*(site.unifi_aps or '').split(','), *done]) - {''}))[:1000] or None
        db.session.commit()
        if done:
            flash(tr('Adopting {n} access point(s). They restart and appear within a few minutes.', n=len(done)), 'success')
        if failed:
            flash(tr('Not adopted: {list}. Check the access point is plugged in and pointed at SafeNet.', list='; '.join(failed)[:400]), 'danger')
        return back
    abort(400)


# ---------------------------------------------------------------------------
# Ruijie Cloud: Reyee access points (RG-RAP...) without WiFiDog show Ruijie's own voucher page. Guests buy on
# SafeNet (the guest app, /app/<slug>?s=<site token>, linked from that page), and SafeNet creates each code
# for the site on Ruijie Cloud too, in the Ruijie package with the same duration.
# ---------------------------------------------------------------------------
RUIJIE_BATCH = 50              # codes copied per site per run (each one is an API call)
_ruijie_clients = {}


def _ruijie_cloud(site):
    key = (site.ruijie_cloud_url, site.ruijie_appid, site.ruijie_secret_enc)
    if key not in _ruijie_clients:
        _ruijie_clients[key] = ruijie.Cloud(site.ruijie_cloud_url, site.ruijie_appid, secretbox.decrypt(site.ruijie_secret_enc))
    return _ruijie_clients[key]


_ruijie_cache = {}             # (what, account) -> (time, value): Ruijie limits how often it may be asked
RUIJIE_CACHE_SECONDS = 300


def _platform_cloud(account):
    """SafeNet's own Ruijie Cloud account, sharing one login (token) with the sites that use it."""
    key = (account[0], account[1], account[2])
    if key not in _ruijie_clients:
        _ruijie_clients[key] = ruijie.Cloud(account[0], account[1], secretbox.decrypt(account[2]))
    return _ruijie_clients[key]


def _ruijie_cached(what, cloud, fn, force=False):
    key = (what, getattr(cloud, 'base', ''), getattr(cloud, 'appid', ''))
    hit = _ruijie_cache.get(key)
    if hit and time.time() - hit[0] < (60 if force else RUIJIE_CACHE_SECONDS):      # forced: at most once a minute
        return hit[1]
    wait = _ruijie_paused(getattr(cloud, 'appid', None))
    if wait:                       # Ruijie asked SafeNet to slow down: the last answer, however old, or nothing
        if hit:
            return hit[1]
        raise ruijie.RuijieError(f'Ruijie asked SafeNet to slow down (too many requests); SafeNet asks again in about {wait} min.')
    try:
        value = fn()
    except ruijie.RuijieError as e:
        if _ruijie_slow_down(getattr(cloud, 'appid', None), e) and hit:
            return hit[1]
        raise
    _ruijie_cache[key] = (time.time(), value)
    return value


def _ruijie_projects(cloud, force=False):
    return _ruijie_cached('projects', cloud, cloud.projects, force)


def _ruijie_where(cloud, force=False):
    """Which project each access point (serial number) is in, read at most every 5 minutes unless forced."""
    return _ruijie_cached('where', cloud, cloud.where, force)


RUIJIE_PAUSE_MINUTES = 15      # Ruijie said "Too many requests": every worker stops asking for a while


def _ruijie_paused(appid):
    """Minutes left of a pause Ruijie asked for (shared by all workers through the database), or 0."""
    row = db.session.get(PlatformSetting, f'ruijie_pause:{appid}'[:64]) if appid else None
    try:
        until = datetime.fromisoformat(row.value) if row and row.value else None
    except ValueError:
        until = None
    left = (until - datetime.utcnow()).total_seconds() if until else 0
    return max(0, -(-int(left) // 60)) if left > 0 else 0


def _ruijie_slow_down(appid, error):
    """When Ruijie's answer was its rate limit, pause asking it. True if it was."""
    if not appid or not ruijie.busy(str(error)):
        return False
    try:
        key = f'ruijie_pause:{appid}'[:64]
        row = db.session.get(PlatformSetting, key) or PlatformSetting(key=key)
        row.value = (datetime.utcnow() + timedelta(minutes=RUIJIE_PAUSE_MINUTES)).isoformat()
        db.session.add(row)
        db.session.commit()
        log.warning('ruijie cloud: too many requests; pausing for %s minutes', RUIJIE_PAUSE_MINUTES)
    except Exception:
        db.session.rollback()
    return True


def _ruijie_info(site):
    try:
        return json.loads(site.ruijie_packages or '{}')
    except ValueError:
        return {}


def _ruijie_package(site, minutes):
    return next((p for p in _ruijie_info(site).get('packages', []) if p.get('minutes') == minutes), None)


def _ruijie_can_use(site, minutes):
    """Can a code of this length log in at the site? On Reyee only if Ruijie Cloud has a package that long:
    without one the guest would pay for a code Ruijie refuses."""
    return site is None or not site.ruijie_ready or _ruijie_package(site, minutes) is not None


RUIJIE_RETRY_MINUTES = 20     # how often packages Ruijie Cloud didn't make are tried again


def _ruijie_retry_packages():
    """Packages sold at a site that Ruijie Cloud still lacks (a project just made there refuses for a while): try again,
    so nobody has to press Read packages again."""
    for site in Site.query.filter(Site.ruijie_group_id.isnot(None)).all():
        if not site.ruijie_ready or _ruijie_paused(site.ruijie_appid):
            continue
        sold = _site_packages(Package.query.filter_by(tenant_id=site.tenant_id, is_active=True), site.id).all()
        if all(_ruijie_package(site, p.validity_minutes) for p in sold):
            continue
        info, now = _ruijie_info(site), int(time.time())
        if now - int(info.get('tried_at') or 0) < RUIJIE_RETRY_MINUTES * 60:
            continue
        site.ruijie_packages = json.dumps({**info, 'tried_at': now})      # before trying: other workers leave it alone
        db.session.commit()
        _ruijie_refresh(site.tenant_id, site.id)


def _ruijie_make_voucher(site, cloud, voucher, package, keep_code=False):
    """Make the voucher on Ruijie Cloud with SafeNet's code; when Ruijie won't take codes it didn't make
    ("Invalid code"), let Ruijie make one and use that code in SafeNet too (remembered for the site).
    keep_code: the code may already be printed or sent, so it is never changed (Ruijie must take it as it is)."""
    info = _ruijie_info(site)
    if keep_code:
        return cloud.create_voucher(site.ruijie_group_id, voucher.code, package)
    if not info.get('ruijie_codes'):
        try:
            return cloud.create_voucher(site.ruijie_group_id, voucher.code, package)
        except ruijie.RuijieError as e:
            if 'invalid code' not in str(e).lower():
                raise
            site.ruijie_packages = json.dumps({**info, 'ruijie_codes': True})
    code = cloud.generate_voucher(site.ruijie_group_id, package)
    if code != voucher.code:
        if Voucher.query.filter(Voucher.code == code, Voucher.id != voucher.id).count() or \
                RadCheck.query.filter_by(username=code).count():
            raise ruijie.RuijieError(f'Ruijie Cloud made a code that is already used here ({code}).')
        _rename_voucher(voucher, code)


def _rename_voucher(voucher, code):
    """Give an unused voucher a new code (its RADIUS rows follow)."""
    old = voucher.code
    for model in (RadCheck, RadReply, RadUserGroup):
        model.query.filter_by(username=old).update({'username': code}, synchronize_session=False)
    RadCheck.query.filter_by(username=code, attribute='Cleartext-Password').update({'value': code}, synchronize_session=False)
    voucher.code = code


def _ruijie_push_site(site, only=None, deadline=None):
    """Copy this site's waiting codes to Ruijie Cloud (only: these voucher ids; deadline: stop by this time.time()).
    A code whose duration has no Ruijie package is marked failed, with why."""
    cloud = _ruijie_cloud(site)
    missing = set()
    waiting = db.session.query(Voucher.id, Voucher.ruijie_state).filter(Voucher.site_id == site.id, Voucher.ruijie_state.in_(('pending', 'catchup')))
    if only is not None:
        waiting = waiting.filter(Voucher.id.in_(list(only) or [0]))
    for vid, state in waiting.order_by(Voucher.id).limit(RUIJIE_BATCH).all():
        if deadline is not None and time.time() > deadline:
            break
        # claim it (another web worker may be copying too)
        if not Voucher.query.filter_by(id=vid, ruijie_state=state).update({'ruijie_state': 'sending', 'ruijie_at': datetime.utcnow()},
                                                                          synchronize_session=False):
            db.session.commit()
            continue
        db.session.commit()
        voucher = db.session.get(Voucher, vid)
        package = _ruijie_package(site, voucher.validity_minutes)
        if package is None:
            voucher.ruijie_state = 'failed'
            voucher.ruijie_note = f'no-package:{voucher.validity_minutes}'
            missing.add(voucher.validity_minutes)
            _ruijie_no_code(vid, f'no Ruijie package lasts {format_minutes(voucher.validity_minutes)}')
            db.session.commit()
            continue
        try:
            _ruijie_make_voucher(site, cloud, voucher, package, keep_code=state == 'catchup')
            voucher.ruijie_state, voucher.ruijie_note = 'ok', None
            db.session.commit()
        except ruijie.RuijieError as e:
            if 'exist' in str(e).lower():          # already made (a retry after a timeout)
                voucher.ruijie_state, voucher.ruijie_note = 'ok', None
                db.session.commit()
            elif state == 'catchup' and 'invalid code' in str(e).lower():     # Ruijie only takes codes it makes
                db.session.rollback()
                Voucher.query.filter_by(id=vid).update({'ruijie_state': 'failed', 'ruijie_note': 'ruijie-codes'})
                _ruijie_no_code(vid, 'Ruijie only takes codes it makes')
                db.session.commit()
            else:
                db.session.rollback()
                Voucher.query.filter_by(id=vid).update({'ruijie_state': state})      # try again next time
                db.session.commit()
                raise
        payment = Payment.query.filter_by(voucher_id=vid).first()
        if payment is not None:
            _payment_sms(payment, db.session.get(Voucher, vid))      # held back until the code was final
            db.session.commit()                                       # (its charge to the business)
    if missing:
        raise ruijie.RuijieError(tr('No Ruijie package lasts {d}. Create one in Ruijie Cloud, then press Read packages again.',
                                    d=', '.join(format_minutes(m) for m in sorted(missing))))


def _ruijie_no_code(voucher_id, why):
    """A paid code that couldn't be made on Ruijie Cloud: the guest paid and can't log in, so tell the business."""
    payment = Payment.query.filter_by(voucher_id=voucher_id).first()
    if payment is not None:
        _payment_problem(payment, 'no_code', why)


def _ruijie_catch_up():
    """Unused codes made before their site was connected to Ruijie Cloud were never sent there, so Ruijie's login
    page refuses them ("Authentication failed"): queue them, keeping their code. Commits."""
    sites = [x for x in Site.query.filter(Site.ruijie_group_id.isnot(None), Site.ruijie_appid.isnot(None)).order_by(Site.id).all() if x.ruijie_ready]
    if not sites:
        return 0
    ready = [x.id for x in sites]
    # codes that work at every site but were filed under a site without Reyee: their home becomes the Reyee site
    reyee_of = {}
    for x in sites:
        reyee_of.setdefault(x.tenant_id, x.id)
    limited = db.session.query(voucher_sites.c.voucher_id)
    for tid, sid in reyee_of.items():
        Voucher.query.filter(Voucher.tenant_id == tid, Voucher.ruijie_state.is_(None), Voucher.status == 'unused',
                             or_(Voucher.site_id.is_(None), Voucher.site_id.notin_(ready)), Voucher.id.notin_(limited),
                             Voucher.is_free.is_(False), Voucher.batch != 'online-payments') \
            .update({'site_id': sid}, synchronize_session=False)
    n = Voucher.query.filter(Voucher.site_id.in_(ready), Voucher.ruijie_state.is_(None), Voucher.status == 'unused') \
        .update({'ruijie_state': 'catchup'}, synchronize_session=False)
    db.session.commit()
    if n:
        log.info('ruijie cloud: %s codes made before their site joined Ruijie are being sent there', n)
    return n


def _ruijie_push_due():
    with ruijie.lane('push'):
        _ruijie_push_due_now()


RUIJIE_STUCK_MINUTES = 10     # a code left 'sending' this long (its worker stopped mid-way) is sent again


def _ruijie_requeue():
    """Codes that can still reach Ruijie Cloud go again, keeping their code (it may be printed or given out already):
    ones left half-sent by a worker that stopped, and ones that failed only because no Ruijie package lasted that long
    and one does now. Commits; returns how many."""
    stuck = Voucher.query.filter(Voucher.ruijie_state == 'sending', or_(Voucher.ruijie_at.is_(None),
                                 Voucher.ruijie_at < datetime.utcnow() - timedelta(minutes=RUIJIE_STUCK_MINUTES))) \
        .update({'ruijie_state': 'catchup'}, synchronize_session=False)
    again = 0
    for site in Site.query.filter(Site.ruijie_group_id.isnot(None)).all():
        if not site.ruijie_ready:
            continue
        have = {p.get('minutes') for p in _ruijie_info(site).get('packages', [])}
        for v in Voucher.query.filter(Voucher.site_id == site.id, Voucher.ruijie_state == 'failed', Voucher.status == 'unused',
                                      Voucher.ruijie_note.like('no-package:%')).limit(500):
            if v.validity_minutes in have:
                v.ruijie_state, v.ruijie_note = 'catchup', None
                again += 1
    db.session.commit()
    if stuck or again:
        log.info('ruijie cloud: %s half-sent and %s package-less codes sent again', stuck, again)
    return stuck + again


def _ruijie_push_now(vouchers, seconds=15):
    """Send just-made codes to Ruijie Cloud before the page shows them (a code Ruijie makes itself replaces SafeNet's,
    so it must be final first); what doesn't make it in time goes on in the background."""
    by_site = {}
    for v in vouchers:
        if v.ruijie_state == 'pending' and v.site_id:
            by_site.setdefault(v.site_id, []).append(v.id)
    deadline = time.time() + seconds
    for sid, ids in by_site.items():
        site = db.session.get(Site, sid)
        if site is None or not site.ruijie_ready or _ruijie_paused(site.ruijie_appid):
            continue
        try:
            with ruijie.lane('push'):
                _ruijie_push_site(site, only=ids, deadline=deadline)
        except Exception as e:
            db.session.rollback()
            log.warning('ruijie cloud: sending new codes for site %s now failed (sent later): %s', sid, e)
    _ruijie_push_soon()


def _ruijie_push_due_now():
    try:
        _ruijie_retry_packages()
    except Exception:
        db.session.rollback()
        log.exception('ruijie packages retry failed')
    try:
        _ruijie_requeue()
    except Exception:
        db.session.rollback()
        log.exception('ruijie requeue failed')
    try:
        _ruijie_catch_up()
    except Exception:
        db.session.rollback()
        log.exception('ruijie catch-up failed')
    for sid in [i for (i,) in db.session.query(Voucher.site_id).filter(Voucher.ruijie_state.in_(('pending', 'catchup'))).distinct()]:
        site = db.session.get(Site, sid) if sid else None
        if site is None or not site.ruijie_ready:
            continue
        try:
            _ruijie_push_site(site)
            if site.ruijie_error:
                site.ruijie_error = None
                db.session.commit()
        except Exception as e:                    # Ruijie Cloud down or keys changed: the codes wait
            db.session.rollback()
            log.warning('ruijie cloud copy for site %s failed: %s', sid, e)
            Site.query.filter_by(id=sid).update({'ruijie_error': safetext.clean(str(e))[:255]})
            db.session.commit()


def _ruijie_push_soon(delay=0):
    """Copy waiting codes now, in the background (a guest who just paid is about to type theirs)."""
    if app.config.get('TESTING'):
        return

    def run():
        time.sleep(delay)
        try:
            with app.app_context():
                _ruijie_push_due()
        except Exception:
            log.exception('ruijie cloud copy failed')
    threading.Thread(target=run, daemon=True).start()


def _ms_utc(ms):
    try:
        return datetime.utcfromtimestamp(int(ms) / 1000) if ms else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _ruijie_sync_site(site, cloud=None, now=None):
    """Read the site's vouchers from Ruijie Cloud (which runs the login there): each code's start and end, and
    which have a phone online now. A code online gets an open session (Live, 'online now'); it closes when the
    phone leaves or the time ends. Ruijie doesn't say which phone uses which code, so no data usage. Commits."""
    now = now or datetime.utcnow()
    cloud = cloud or _ruijie_cloud(site)
    try:      # the phones themselves, as Ruijie Cloud's Clients page shows them
        phones = cloud.clients(site.ruijie_group_id)
        site.ruijie_clients, site.ruijie_clients_at = json.dumps(phones), now
    except ruijie.RuijieError as e:
        if ruijie.busy(str(e)):
            raise
        log.warning('ruijie cloud: reading phones for site %s failed: %s', site.id, e)
        phones = []
    by_mac = {_mac_norm(p.get('mac')): p for p in phones}
    theirs = {str(v.get('voucherCode') or ''): v for v in cloud.vouchers(site.ruijie_group_id)}
    theirs.pop('', None)
    if site.ruijie_error and ruijie.busy(site.ruijie_error):       # Ruijie answers again
        site.ruijie_error = None
    # which phone each code is on, from Ruijie's own login records (the latest login of each phone wins)
    try:
        logins = sorted(cloud.logins(site.ruijie_group_id), key=lambda x: int(x.get('loginTimes') or 0))
    except ruijie.RuijieError as e:
        if ruijie.busy(str(e)):
            raise
        log.warning('ruijie cloud: reading logins for site %s failed: %s', site.id, e)
        logins = []
    _ruijie_enforce(site, cloud, logins)
    _ruijie_ap_watch(site, cloud, now)
    phone_of = {}
    for x in logins:
        mac = _mac_norm(x.get('userMac'))
        if mac and str(x.get('account') or '') in theirs:
            phone_of[str(x['account'])] = mac
    station = f'ruijie-{site.id}'
    mine = {v.code: v for v in Voucher.query.filter(Voucher.tenant_id == site.tenant_id, Voucher.code.in_(list(theirs) or ['-']))}
    rows = {r.username: r for r in RadAcct.query.filter(RadAcct.calledstationid == station, RadAcct.acctstoptime.is_(None))}
    for code, r in theirs.items():
        voucher = mine.get(code)
        if voucher is None:
            continue
        if phone_of.get(code) and voucher.first_mac != phone_of[code]:
            voucher.first_mac = phone_of[code]
        started, ends = _ms_utc(r.get('loginTime')), _ms_utc(r.get('expiryTime'))
        if started:
            if not voucher.first_used_at:
                voucher.first_used_at = started
            if ends:
                voucher.expires_at = ends
            if voucher.status == 'unused':
                voucher.status = 'active'
        online = int(r.get('currentClients') or 0) > 0 and voucher.state not in ('expired', 'disabled')
        row = rows.pop(code, None)
        if online and row is None:
            sid = secrets.token_hex(8)
            row = RadAcct(acctsessionid=sid, acctuniqueid=hashlib.md5(f'ruijie:{site.id}:{sid}'.encode()).hexdigest(),
                          username=code, nasipaddress='', groupname='', acctterminatecause='', calledstationid=station,
                          callingstationid='', framedipaddress='', nasporttype='Wireless-802.11',
                          acctstarttime=now, acctupdatetime=now, acctsessiontime=0, acctinputoctets=0, acctoutputoctets=0)
            db.session.add(row)
        elif online:
            row.acctupdatetime = now
            row.acctsessiontime = int((now - row.acctstarttime).total_seconds())
        elif row is not None:
            row.acctstoptime = now
            row.acctterminatecause = 'Session-Timeout' if voucher.state == 'expired' else 'Lost-Carrier'
            row = None
        phone = by_mac.get(_mac_norm(voucher.first_mac)) if row is not None and voucher.first_mac else None
        if phone is not None:           # the phone this code was used on (see guest_app_ruijie_link): its data
            db.session.flush()
            row.callingstationid = voucher.first_mac.upper().replace(':', '-')
            row.framedipaddress = str(phone.get('ip') or '')[:15]
            down, up = int(phone.get('down') or 0), int(phone.get('up') or 0)
            last = db.session.get(OmadaCounter, row.radacctid)
            if last is None:
                last = OmadaCounter(radacct_id=row.radacctid, down=0, up=0)
                db.session.add(last)
            # Ruijie's counters restart when the phone reconnects: then all of the new count is new usage
            row.acctoutputoctets = (row.acctoutputoctets or 0) + (down - last.down if down >= last.down else down)
            row.acctinputoctets = (row.acctinputoctets or 0) + (up - last.up if up >= last.up else up)
            last.down, last.up = down, up
    for row in rows.values():           # codes Ruijie no longer has
        row.acctstoptime, row.acctterminatecause = now, 'Lost-Carrier'
    db.session.commit()


RUIJIE_VOUCHER_LOGIN = '15'     # Ruijie's authType of a voucher login (8 is One-Click, the free login)


def _ruijie_kick_reason(site, login, codes):
    """Why this phone logged in on Ruijie should be logged out, or None: its SafeNet code ended or was disabled (Ruijie
    doesn't always log it out), or it came in free (One-Click: the login page's "Try free") while the free trial is off
    here (Ruijie keeps allowing One-Click as long as the uploaded page asked for it)."""
    if str(login.get('onlineStatus')) != '1':
        return None
    v = codes.get(str(login.get('account') or ''))
    if v is not None:
        return f'code {v.state}' if v.state in ('expired', 'disabled') else None
    if str(login.get('authType')) != RUIJIE_VOUCHER_LOGIN and not _guest_trial(db.session.get(Tenant, site.tenant_id), site):
        return 'free login, trial off'
    return None


def _ruijie_enforce(site, cloud, logins, only_mac=None, free=False):
    """Log out the phones that shouldn't be on (see _ruijie_kick_reason); `only_mac`: that phone, whatever it has;
    `free`: also every free login now. Returns the phones (MACs) logged out."""
    accounts = [str(x.get('account') or '') for x in logins if str(x.get('onlineStatus')) == '1']
    codes = {v.code: v for v in Voucher.query.filter(Voucher.tenant_id == site.tenant_id, Voucher.code.in_(accounts or ['-']))}
    done = []
    for x in logins:
        if str(x.get('onlineStatus')) != '1':
            continue
        if only_mac is not None:
            why = 'by hand' if _mac_norm(x.get('userMac')) == only_mac else None
        else:
            why = _ruijie_kick_reason(site, x, codes)
            if why is None and free and str(x.get('account') or '') not in codes and str(x.get('authType')) != RUIJIE_VOUCHER_LOGIN:
                why = 'free login'
        if not why:
            continue
        try:
            cloud.kick(site.ruijie_group_id, x)
            x['onlineStatus'] = 0
            done.append(_mac_norm(x.get('userMac')))
            log.info('ruijie cloud: site %s logged out %s (%s)', site.id, x.get('account'), why)
        except ruijie.RuijieError as e:
            if ruijie.busy(str(e)):
                raise
            log.warning('ruijie cloud: logging out %s at site %s failed: %s', x.get('account'), site.id, e)
    return done


RUIJIE_SYNC_SECONDS = 180      # at most this often; less when the day's requests run short (see _ruijie_sync_gap)
# Ruijie Cloud allows an App ID 5,000 requests a day. Each kind of work may use the day's requests up to its share,
# so the background sync can never use what's needed for codes guests paid for.
RUIJIE_SHARES = {'sync': 0.65, 'page': 0.90, 'push': 0.98}
_ruijie_sync_cost = {}         # site id -> requests its last sync took (this worker)


def _ruijie_day():
    return datetime.utcnow().date()


def _ruijie_used(appid, day=None):
    """Requests made today with this App ID (all workers)."""
    row = RuijieUsage.query.filter_by(appid=(appid or '')[:64], day=day or _ruijie_day()).first()
    return row.calls if row else 0


def _ruijie_reset_text():
    """When Ruijie's day starts again, in local time (Ruijie counts by UTC day)."""
    return (datetime.combine(_ruijie_day() + timedelta(days=1), datetime.min.time()) + _local_offset()).strftime('%H:%M')


def _ruijie_meter(appid, lane):
    """Called before every request to Ruijie Cloud: count it, or refuse when this kind of work has used its share
    of the day's requests. Runs on its own connection so it never commits the caller's work."""
    appid, day, limit = (appid or '')[:64], _ruijie_day(), Config.RUIJIE_DAILY_LIMIT
    cap = int(limit * RUIJIE_SHARES.get(lane, RUIJIE_SHARES['page']))
    try:
        with db.engine.begin() as conn:
            row = conn.execute(text('SELECT calls FROM ruijie_usage WHERE appid = :a AND day = :d'), {'a': appid, 'd': day}).first()
            used = row[0] if row else 0
            if used >= cap:
                raise ruijie.RuijieError(f"SafeNet has used today's Ruijie Cloud requests for this ({used:,} of {limit:,}); "
                                         f"it continues after {_ruijie_reset_text()}.")
            sync = 1 if lane == 'sync' else 0
            if row:
                conn.execute(text('UPDATE ruijie_usage SET calls = calls + 1, sync_calls = sync_calls + :s WHERE appid = :a AND day = :d'),
                             {'a': appid, 'd': day, 's': sync})
            else:
                conn.execute(text('INSERT INTO ruijie_usage (appid, day, calls, sync_calls) VALUES (:a, :d, 1, :s)'),
                             {'a': appid, 'd': day, 's': sync})
    except ruijie.RuijieError:
        raise
    except Exception:                  # counting failed (e.g. two workers made today's row at once): don't block the request
        log.warning('ruijie cloud: counting a request failed', exc_info=True)


ruijie.meter = _ruijie_meter


def _ruijie_sync_gap(appid, site_ids):
    """Seconds between syncs of one App ID's sites so the sync's share of today's requests lasts the day,
    never less than RUIJIE_SYNC_SECONDS; None when the share is used up."""
    left = int(Config.RUIJIE_DAILY_LIMIT * RUIJIE_SHARES['sync']) - _ruijie_used(appid)
    if left <= 0:
        return None
    now = datetime.utcnow()
    secs_left = (datetime.combine(now.date() + timedelta(days=1), datetime.min.time()) - now).total_seconds()
    cost = sum(_ruijie_sync_cost.get(sid, 4) for sid in site_ids)
    return max(RUIJIE_SYNC_SECONDS, secs_left * cost / left)


def _ruijie_sync_due():
    """Sync each Ruijie site across all web workers: every 3 minutes at most, less often when the day's requests
    would otherwise run out (see _ruijie_sync_gap)."""
    rows = db.session.query(Site.id, Site.ruijie_appid).filter(Site.ruijie_group_id.isnot(None), Site.ruijie_appid.isnot(None)).all()
    by_appid = {}
    for sid, appid in rows:
        by_appid.setdefault(appid, []).append(sid)
    with ruijie.lane('sync'):
        for appid, sids in by_appid.items():
            if _ruijie_paused(appid):
                continue
            gap = _ruijie_sync_gap(appid, sids)
            if gap is None:
                continue
            cutoff = datetime.utcnow() - timedelta(seconds=gap - 5)
            for sid in sids:
                claimed = Site.query.filter(Site.id == sid, or_(Site.ruijie_synced_at.is_(None), Site.ruijie_synced_at < cutoff)) \
                    .update({'ruijie_synced_at': datetime.utcnow()}, synchronize_session=False)
                db.session.commit()
                if not claimed:
                    continue
                before = ruijie.requests_made()
                try:
                    _ruijie_sync_site(db.session.get(Site, sid))
                except Exception as e:          # Ruijie Cloud down: try again next time
                    db.session.rollback()
                    log.warning('ruijie cloud: reading guests for site %s failed: %s', sid, e)
                    if _ruijie_slow_down(appid, e):
                        break
                finally:
                    _ruijie_sync_cost[sid] = max(1, ruijie.requests_made() - before)


def _ruijie_loop():
    try:      # codes a restart caught halfway through (claimed, never finished) go back in the queue
        with app.app_context():
            Voucher.query.filter_by(ruijie_state='sending').update({'ruijie_state': 'pending'}, synchronize_session=False)
            db.session.commit()
    except Exception:
        log.exception('ruijie cloud: resetting unfinished codes failed')
    while True:
        time.sleep(60)
        try:
            with app.app_context():
                _ruijie_push_due()
                _ruijie_sync_due()
        except Exception:
            log.exception('ruijie cloud copy failed')


def _ruijie_read(site, cloud):
    """Read the account's projects, choose this site's (the only one, or the one picked), and its packages."""
    info = {'projects': cloud.projects(), 'packages': [], 'tried_at': int(time.time())}
    ids = [p[0] for p in info['projects']]
    if site.ruijie_group_id not in ids:
        # SafeNet's own account holds many businesses' projects: only the platform admin picks one
        site.ruijie_group_id = ids[0] if len(ids) == 1 and not site.ruijie_managed else None
    site.ruijie_group_name = dict(info['projects']).get(site.ruijie_group_id)
    if site.ruijie_managed:          # SafeNet's account: keep only this business's own project, never the others' names
        info['projects'] = [p for p in info['projects'] if p[0] == site.ruijie_group_id]
    if site.ruijie_group_id:
        info['packages'] = cloud.packages(site.ruijie_group_id)
        info['create_error'] = _ruijie_make_packages(site, cloud, info['packages'])
        if info['create_error'] is not None:
            info['packages'] = cloud.packages(site.ruijie_group_id)
    site.ruijie_packages = json.dumps(info)


def _ruijie_refresh(tenant, site_id=None):
    """Re-read Ruijie Cloud for the business's connected sites (one, or all for an all-sites package),
    creating packages SafeNet sells that Ruijie doesn't have yet."""
    for site in Site.query.filter_by(tenant_id=tenant).all():
        if not site.ruijie_ready or (site_id and site.id != site_id):
            continue
        try:
            _ruijie_read(site, _ruijie_cloud(site))
            site.ruijie_error = None
        except ruijie.RuijieError as e:
            site.ruijie_error = str(e)[:255]
        db.session.commit()


def _ruijie_refresh_soon(package):
    tenant, site_id = package.tenant_id, package.site_id
    if not Site.query.filter(Site.tenant_id == tenant, Site.ruijie_group_id.isnot(None)).count():
        return
    if app.config.get('TESTING'):
        return _ruijie_refresh(tenant, site_id)

    def run():
        try:
            with app.app_context():
                _ruijie_refresh(tenant, site_id)
        except Exception:
            log.exception('ruijie cloud refresh failed')
    threading.Thread(target=run, daemon=True).start()


def _ruijie_make_packages(site, cloud, have):
    """Create on Ruijie Cloud a package for each duration sold at the site that has none there, so the business
    only makes packages in SafeNet. None if nothing was needed, '' if all were made, else Ruijie's reason."""
    minutes = {p.get('minutes') for p in have}
    wanted = {}
    now = datetime.utcnow()
    for p in _site_packages(Package.query.filter_by(tenant_id=site.tenant_id, is_active=True), site.id).order_by(Package.price):
        # with the time offers add (live now, or starting later)
        durations = {p.validity_minutes} | {o.terms(p)[1] for o in Offer.query.filter(
            Offer.tenant_id == site.tenant_id, Offer.is_active.is_(True), Offer.bonus_minutes > 0,
            or_(Offer.package_id.is_(None), Offer.package_id == p.id), or_(Offer.site_id.is_(None), Offer.site_id == site.id),
            or_(Offer.ends_at.is_(None), Offer.ends_at > now))}
        for m in sorted(durations):
            if m not in minutes and m not in wanted:
                wanted[m] = p
    if not wanted:
        return None
    for m, p in wanted.items():
        try:
            cloud.create_package(site.ruijie_group_id, f'SafeNet {format_minutes(m)}', m, devices=p.max_devices or 1, price=f'{p.price:.0f}',
                                 down_kbps=ruijie.kbps(p.plan.download_speed if p.plan else ''), up_kbps=ruijie.kbps(p.plan.upload_speed if p.plan else ''))
        except ruijie.RuijieError as e:
            log.warning('ruijie cloud refused to create a package for site %s: %s', site.id, e)
            return str(e)[:200]
    return ''


def _ruijie_status(site):
    """What the Sites page shows: projects, packages, codes copied, and SafeNet packages with no Ruijie package to match."""
    info = _ruijie_info(site)
    counts = dict(db.session.query(Voucher.ruijie_state, func.count(Voucher.id)).filter(Voucher.site_id == site.id,
                  Voucher.ruijie_state.isnot(None)).group_by(Voucher.ruijie_state).all())
    have = {p.get('minutes') for p in info.get('packages', [])}
    sold = _site_packages(Package.query.filter_by(tenant_id=site.tenant_id, is_active=True), site.id).all()
    return {'projects': info.get('projects', []),
            'packages': [{**p, 'label': format_minutes(p['minutes']) if p.get('minutes') else '?'} for p in info.get('packages', [])],
            'ok': counts.get('ok', 0), 'waiting': counts.get('pending', 0) + counts.get('sending', 0), 'failed': counts.get('failed', 0),
            'unmatched': [p for p in sold if p.validity_minutes not in have],
            'create_error': info.get('create_error') or '',
            'buy_url': url_for('guest_app', slug=db.session.get(Tenant, site.tenant_id).slug, s=site.portal_token, _external=True)
                       if site.portal_token else ''}


RUIJIE_PORTAL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ruijie_portal')


RUIJIE_PAGE_TEXT = {
    'en': {'timeout': "We didn't hear back about your payment. If money left your account, use the code sent to you by SMS.",
           'failed': 'Payment not completed: {reason}', 'bad_code': "That code didn't work. Check it and try again.",
           'login_failed': "Paid, but connecting didn't work yet. Tap Connect with your code below.",
           'unreachable': "Buying isn't available on this Wi-Fi right now. If you have a voucher, use the Voucher tab.",
           'trial_refused': 'The free trial is used up on this phone today. Choose a package to connect.'},
    'sw': {'timeout': 'Hatujapata jibu la malipo yako. Kama pesa imekatwa, tumia namba uliyotumiwa kwa SMS.',
           'failed': 'Malipo hayajakamilika: {reason}', 'bad_code': 'Namba hiyo haikufanya kazi. Iangalie kisha ujaribu tena.',
           'login_failed': 'Umelipa, lakini kuunganisha bado hakujafanikiwa. Bonyeza Unganisha ukiwa na namba yako hapa chini.',
           'unreachable': 'Kununua hakupatikani kwenye Wi-Fi hii sasa. Kama una vocha, tumia sehemu ya Vocha.',
           'trial_refused': 'Jaribio la bure limeshatumika kwenye simu hii leo. Chagua kifurushi ili kuunganishwa.'},
}


def _ruijie_portal_pages(site, tenant, th):
    """SafeNet's own login page for this site, in each language, cut into the parts the Ruijie page shows."""
    packages = _guest_packages(tenant, site.id)
    can_buy = paylib.is_ready(_tenant_account(tenant)) and bool(packages)
    networks = payment_networks(tenant)
    pages = {}
    for lang in portal_ui.LANGS:
        full = portal_ui.login_page(th, lang, packages=packages, buy_enabled=can_buy, networks=networks, logo_base='img/', lang_url='#',
                                    android_app=_android_app_link(),
                                    trial=_guest_trial(tenant, site) and {**_guest_trial(tenant, site), 'every': 'day'})
        body = re.search(r'<body class="([^"]*)">(.*)<script>(.*?)</script>\s*</body>', full, re.S)
        card = lambda html: re.search(r'<div class="card">(.*?)</div>\s*<div class="foot">', html, re.S).group(1)
        mark = 987654321                 # stands for the amount (formatted by money(), so it can't be a plain word)
        info = {'amount': mark, 'currency': '', 'phone': '@@PHONE@@', 'package': '@@PACKAGE@@', 'gift_phone': ''}
        wait = card(portal_ui.waiting_page(th, lang, ref='x', info=info)).replace(portal_ui.money('', mark), '@@AMOUNT@@')
        wait_gift = card(portal_ui.waiting_page(th, lang, ref='x', info={**info, 'gift_phone': '255799999999'})) \
            .replace(portal_ui.money('', mark), '@@AMOUNT@@').replace(portal_ui.local_phone('255799999999'), '@@FRIEND@@')
        t = lambda key, **kw: portal_ui.t(lang, key, **kw)
        connecting = (f'<div class="alert ok" role="alert">{portal_ui.icon("check", 18)}<span>{t("paid_ok")}</span></div>'
                      f'<div class="codebox"><div><small>{t("your_code")}</small><b id="vcode">@@CODE@@</b></div></div>'
                      f'<p class="hint" style="margin-top:6px">{t("keep_code")}</p>'
                      f'<button class="btn loading" type="button" disabled><span class="spinner" aria-hidden="true"></span>{t("busy_connect")}</button>')
        gift_sent = (f'<div class="center"><div class="state-ic ok">{portal_ui.icon("check", 36, 2.6)}</div><h2>{t("gift_ok")}</h2>'
                     f'<p class="lead">{portal_ui.e(t("gift_lead", package="", phone="@@FRIEND@@")).replace("  ", " ")}</p></div>'
                     f'<button class="btn ghost" type="button" onclick="Portal.payment=null;Portal.render()">{t("gift_again")}</button>')
        pages[lang] = {'vars': re.search(r'<html lang="[^"]*" style="([^"]*)">', full).group(1), 'body_class': body.group(1),
                       'body': body.group(2), 'script': body.group(3), 'wait': wait, 'wait_gift': wait_gift,
                       'connecting': connecting, 'gift_sent': gift_sent}
    css = re.search(r'<style>(.*?)</style>', full, re.S).group(1)
    texts = {lang: {**RUIJIE_PAGE_TEXT[lang], 'pay': portal_ui.t(lang, 'pay', price='{price}'), 'offer': portal_ui.t(lang, 'offer'),
                    'offer_free': portal_ui.t(lang, 'offer_free', time='{time}'), 'offer_off': portal_ui.t(lang, 'offer_off', n='{n}')}
             for lang in portal_ui.LANGS}
    return pages, css, texts


def _ruijie_portal_config(site, tenant, logo=''):
    """What the Ruijie page shows: the business's current SafeNet login page, cut into parts (see _ruijie_portal_pages)."""
    th = portal_ui.theme({**portal_config(tenant), 'logo_url': logo})
    pages, css, texts = _ruijie_portal_pages(site, tenant, th)
    return {'base': Config.PUBLIC_URL or request.host_url.rstrip('/'), 'slug': tenant.slug, 'site': site.portal_token,
            'name': th['name'], 'lang': th['language'], 'pages': pages, 'css': css, 'texts': texts,
            'alert_icon': portal_ui.icon('alert', 18)}


@app.route('/app/<slug>/ruijie.js')
def guest_app_ruijie_page(slug):
    """The Ruijie page (uploaded once to Ruijie Cloud) loads this each time it opens: the business's current page
    (portal settings, packages, logo) and the latest page code. Unless that page already started without it."""
    tenant = _guest_app_tenant(slug)
    site = Site.query.filter_by(tenant_id=tenant.id, portal_token=request.args.get('s', '')[:24]).first()
    if site is None:
        abort(404)
    logo = (Config.PUBLIC_URL or request.host_url.rstrip('/')) + url_for('portal_logo', slug=tenant.slug,
                                                                         v=portal_config(tenant).get('logo_version') or 1) \
        if tenant.portal_logo_at else ''
    with open(os.path.join(RUIJIE_PORTAL_DIR, 'portal.js'), encoding='utf-8') as f:
        logic = f.read()
    body = ('(function () {\nif (Portal && Portal.started) return;\n'
            f'Object.assign(SAFENET, {json.dumps(_ruijie_portal_config(site, tenant, logo))});\n{logic}\n}})();\n')
    resp = make_response(body)
    resp.headers['Content-Type'] = 'application/javascript; charset=utf-8'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _ruijie_load_config(tenant, site=None):
    """Ruijie's settings for the uploaded page. The free trial button uses Ruijie's one-click login, which Ruijie
    itself limits per phone per day (Ruijie reads these when the page is uploaded)."""
    trial = _guest_trial(tenant, site)
    plan = db.session.get(Plan, tenant.guest_trial_plan_id) if trial and tenant.guest_trial_plan_id else None
    mbps = lambda speed: str(min(1000, -(-ruijie.kbps(speed) // 1024))) if speed else '0'      # kbps -> whole Mbps, rounded up
    return {'post_url': 'http://www.google.com',
            'oneclick': {'oneclick_validity': str(min(720, trial['minutes'])) if trial else '0',
                         'oneclick_qos': {'up_rate': mbps(plan.upload_speed) if plan else '0',
                                          'down_rate': mbps(plan.download_speed) if plan else '0'},
                         'oneclick_times': '1' if trial else '0'},
            'custom_html': {'login_options': ['voucher', 'pass'] if trial else ['voucher'], 'lang': ['en_US']}}


def _ruijie_portal_zip(site, tenant):
    """Ruijie Cloud's custom HTML login page (Captive Portal -> Custom HTML), made for this site: the same page
    guests get from SafeNet (packages, mobile money, voucher), logging them in through Ruijie with the code."""
    has_logo = bool(tenant.portal_logo_at)
    config = _ruijie_portal_config(site, tenant, logo='img/logo.png' if has_logo else '')
    with open(os.path.join(RUIJIE_PORTAL_DIR, 'portal.js'), encoding='utf-8') as f:
        logic = f.read()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(RUIJIE_PORTAL_DIR):
            for name in sorted(files):
                path = os.path.join(root, name)
                arc = os.path.relpath(path, RUIJIE_PORTAL_DIR).replace(os.sep, '/')
                if arc == 'portal.js':
                    continue                              # served by SafeNet; its copy goes into js/index.js
                if arc == 'js/index.js':
                    with open(path, encoding='utf-8') as f:
                        z.writestr(arc, f.read().replace('{/*SAFENET_CONFIG*/}', json.dumps(config), 1)
                                   .replace('/*PORTAL_COPY*/', logic, 1))
                elif arc == 'loadConfig.json':
                    z.writestr(arc, 'loadConfig(' + json.dumps(_ruijie_load_config(tenant, site), indent=2) + ');')
                else:
                    z.write(path, arc)
        for info in portal_ui.NETWORKS.values():          # the network logos on the page
            z.write(os.path.join(app.static_folder, 'img', info['logo']), 'img/' + info['logo'])
        if has_logo:
            z.writestr('img/logo.png', db.session.query(Tenant.portal_logo).filter(Tenant.id == tenant.id).scalar() or b'')
        else:                                             # Ruijie's template has one; keep the file
            z.write(os.path.join(app.static_folder, 'img', 'app-192.png'), 'img/logo.png')
    return buf.getvalue()


@app.route('/sites/<int:site_id>/ruijie-portal.zip')
@login_required
@role_required('admin')
def site_ruijie_portal(site_id):
    site = owned_or_404(Site, site_id)
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
        db.session.commit()
    tenant = db.session.get(Tenant, site.tenant_id)
    name = re.sub(r'[^A-Za-z0-9]+', '-', f'{tenant.slug}-{site.name}').strip('-').lower()[:60] or 'site'
    return Response(_ruijie_portal_zip(site, tenant), mimetype='application/zip',
                    headers={'Content-Disposition': f'attachment; filename="safenet-ruijie-{name}.zip"'})


RUIJIE_SN = re.compile(r'^[A-Z0-9]{8,20}$')


def _platform_ruijie():
    """SafeNet's own Ruijie Cloud account (server, App ID, encrypted secret), or None if it isn't set."""
    get = lambda k: (db.session.get(PlatformSetting, k) or PlatformSetting()).value
    url, appid, secret = get('ruijie_cloud'), get('ruijie_appid'), get('ruijie_secret')
    return (url, appid, secret) if url and appid and secret else None


def _name_words(text):
    return re.findall(r'[a-z0-9]+', (text or '').lower())


def _project_owner(name, tenants):
    """The business a Ruijie project belongs to by its name: the one whose name it starts with ("USMART - TICD" is
    USMART's). When several fit ("Kariakoo" and "Kariakoo Spot"), the longest name wins. None if none fits."""
    words, best = _name_words(name), None
    for t in tenants:
        mine = _name_words(t.name)
        if mine and words[:len(mine)] == mine and (best is None or len(mine) > len(_name_words(best.name))):
            best = t
    return best


def _site_serials(site):
    return [x for x in re.split(r'[\s,;]+', (site.ruijie_sn or '').upper()) if x]


def _project_by_serial(site, found):
    """The project holding a site's access points, from `found` ({serial: (groupId, name)} read from Ruijie Cloud).
    Returns ((groupId, name) or None, problem or None). Refused: serials spread over several projects, a project another
    site already uses, or a project named after another business (someone typing a serial number that isn't theirs)."""
    groups = {found[sn] for sn in _site_serials(site) if sn in found}
    if not groups:
        return None, None
    if len(groups) > 1:
        return None, 'The access points are in different Ruijie projects (' + ', '.join(sorted(n for _, n in groups)) + \
            '). Put all of this site\'s access points in one project.'
    group, name = groups.pop()
    other = Site.query.filter(Site.ruijie_group_id == group, Site.id != site.id).first()
    if other is not None:
        return None, f'Project "{name}" is already used by another site. Ask SafeNet to check the serial number.'
    owner = _project_owner(name, Tenant.query.all())
    if owner is not None and owner.id != site.tenant_id:
        return None, f'Project "{name}" belongs to another business. Ask SafeNet to check the serial number.'
    return (group, name), None


def _ruijie_assign(site, group):
    """Give a SafeNet-managed site its Ruijie project, read it and make the packages. Returns a problem, or None."""
    other = Site.query.filter(Site.ruijie_group_id == group, Site.id != site.id).first() if group else None
    if other is not None:
        return f'That project is already used by "{other.name}".'
    first = site.ruijie_group_id is None
    site.ruijie_group_id = group
    try:
        _ruijie_read(site, _ruijie_cloud(site))
        site.ruijie_error = None
    except ruijie.RuijieError as e:
        site.ruijie_error = str(e)[:255]
        db.session.commit()
        return f'Ruijie Cloud: {e}'
    db.session.commit()
    if group and first:
        owner = Admin.query.filter_by(tenant_id=site.tenant_id, role='owner').first()
        if owner:
            send_mail(owner.email, 'Your Reyee Wi-Fi is connected to SafeNet',
                      f'Your access points at "{site.name}" are now connected to SafeNet. Guests who join the Wi-Fi see your '
                      f'login page, pay with mobile money and are connected by themselves. You see them on the Live page.\n')
        _ruijie_push_soon()
    return None


def _ruijie_match(site, found=None):
    """A waiting managed site: find the project its access points (serial numbers) are in, in SafeNet's account, and
    connect it. Returns [(groupId, name)] when connected, else []."""
    if not site.ruijie_managed or site.ruijie_group_id or not _site_serials(site):
        return []
    try:
        if found is None:
            found = _ruijie_where(_ruijie_cloud(site), force=True)
    except ruijie.RuijieError as e:
        site.ruijie_error = str(e)[:255]
        db.session.commit()
        return []
    hit, problem = _project_by_serial(site, found)
    site.ruijie_error = problem
    db.session.commit()
    if hit and not _ruijie_assign(site, hit[0]):
        return [hit]
    return []


def _ruijie_ask_safenet(site):
    """The business gives its access points' serial numbers; SafeNet adds them to its own Ruijie Cloud account."""
    back = redirect(url_for('sites_page', open=f'ruijie-{site.id}'))
    account = _platform_ruijie()
    if account is None:
        abort(404)
    sns = [x for x in re.split(r'[\s,;]+', (request.form.get('sn') or '').upper()) if x]
    if not sns or len(sns) > 20 or not all(RUIJIE_SN.match(x) for x in sns):
        flash(tr("Enter the serial number (SN) from the access point's label, e.g. G1UB16E017692. Several: one per line."), 'warning')
        return back
    taken = [x for o in Site.query.filter(Site.ruijie_sn.isnot(None), Site.id != site.id) for x in _site_serials(o) if x in sns]
    if taken:
        flash(tr('This access point ({sn}) is already registered at another site. Contact SafeNet.', sn=taken[0]), 'danger')
        return back
    site.ruijie_managed = True
    site.ruijie_sn = ', '.join(dict.fromkeys(sns))[:255]
    site.ruijie_ssid = (request.form.get('ssid') or '').strip()[:32] or None
    site.ruijie_cloud_url, site.ruijie_appid, site.ruijie_secret_enc = account
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
    site.ruijie_error = None
    db.session.commit()
    if _ruijie_match(site) and site.ruijie_group_id:
        flash(tr('Your access points are connected: your project "{name}" was found in SafeNet\'s Ruijie Cloud.',
                 name=site.ruijie_group_name or site.ruijie_group_id), 'success')
        return back
    tenant = db.session.get(Tenant, site.tenant_id)
    for admin in Admin.query.filter_by(is_superadmin=True, is_active=True):
        send_mail(admin.email, f'Reyee to set up: {tenant.name} · {site.name}',
                  f'{tenant.name} asked SafeNet to set up Reyee access points at "{site.name}".\n'
                  f'Serial numbers: {site.ruijie_sn}\nWi-Fi name: {site.ruijie_ssid or "(not given)"}\n\n'
                  f'Add them to a project in SafeNet\'s Ruijie Cloud account, then pick that project at {_link("platform_reyee")}\n')
    flash(tr('Thank you! SafeNet will add your access point and set up the login page. You will get an email when it is ready.'), 'success')
    return back


@app.route('/platform/reyee')
@login_required
@superadmin_required
def platform_reyee():
    """Reyee access points in SafeNet's own Ruijie Cloud account: the businesses waiting, and the ones running."""
    account = _platform_ruijie()
    projects, error = [], None
    if account:
        try:
            projects = _ruijie_projects(_platform_cloud(account))
        except ruijie.RuijieError as e:
            error = str(e)
    sites = Site.query.filter_by(ruijie_managed=True).order_by(Site.ruijie_group_id.isnot(None), Site.id).all()
    used = {s.ruijie_group_id: s for s in Site.query.filter(Site.ruijie_group_id.isnot(None))}
    tenants = Tenant.query.all()
    owner = {g: _project_owner(n, tenants) for g, n in projects}
    found = {}                     # site id -> (groupId, name): the project its serial numbers are in
    waiting = [s for s in sites if not s.ruijie_group_id and _site_serials(s)]
    if account and waiting and not error:
        try:
            where = _ruijie_where(_platform_cloud(account))
            for s in waiting:
                groups = {where[sn] for sn in _site_serials(s) if sn in where}
                if len(groups) == 1:
                    found[s.id] = groups.pop()
        except ruijie.RuijieError as e:
            error = str(e)
    return render_template('platform/reyee.html', account=account, projects=projects, error=error, sites=sites, used=used,
                           owner=owner, found=found,
                           tenants={t.id: t for t in Tenant.query.all()}, clouds=ruijie.CLOUDS,
                           cloud_name=ruijie.CLOUDS.get(account[0]) if account else None, allowed_host=urlparse(Config.PUBLIC_URL or request.host_url).hostname,
                           requests=_ruijie_requests_today(account[1]) if account else None)


def _ruijie_requests_today(appid):
    row = RuijieUsage.query.filter_by(appid=(appid or '')[:64], day=_ruijie_day()).first()
    limit = Config.RUIJIE_DAILY_LIMIT
    return {'calls': row.calls if row else 0, 'sync': row.sync_calls if row else 0, 'limit': limit,
            'sync_cap': int(limit * RUIJIE_SHARES['sync']), 'resets': _ruijie_reset_text()}


@app.route('/platform/reyee/keys', methods=['POST'])
@login_required
@superadmin_required
def platform_reyee_keys():
    """Save SafeNet's Ruijie Cloud keys (checked with Ruijie first, secret encrypted); managed sites use them."""
    _check_csrf()
    appid = (request.form.get('appid') or '').strip()[:128]
    secret = (request.form.get('secret') or '').strip()
    old = _platform_ruijie()
    if not appid or not (secret or old):
        flash('Enter the App ID and App secret Ruijie gave you.', 'danger')
        return redirect(url_for('platform_reyee'))
    try:
        found = ruijie.find_cloud(appid, secret or secretbox.decrypt(old[2]), request.form.get('cloud') or next(iter(ruijie.CLOUDS)))
    except ruijie.RuijieError as e:
        flash(f'Ruijie Cloud: {e}', 'danger')
        return redirect(url_for('platform_reyee'))
    values = {'ruijie_cloud': found, 'ruijie_appid': appid, 'ruijie_secret': secretbox.encrypt(secret) if secret else old[2]}
    for key, value in values.items():
        row = db.session.get(PlatformSetting, key) or PlatformSetting(key=key)
        row.value = value
        db.session.add(row)
    # sites already connected with these keys (set up before) become SafeNet-managed too, keeping their project
    Site.query.filter(or_(Site.ruijie_managed.is_(True), Site.ruijie_appid == appid)).update(
        {'ruijie_managed': True, 'ruijie_cloud_url': found, 'ruijie_appid': appid, 'ruijie_secret_enc': values['ruijie_secret']},
        synchronize_session=False)
    for site in Site.query.filter_by(ruijie_managed=True):          # forget the account's project list read before
        info = _ruijie_info(site)
        if info.get('projects'):
            info['projects'] = [p for p in info['projects'] if p[0] == site.ruijie_group_id]
            site.ruijie_packages = json.dumps(info)
    db.session.commit()
    flash(f'Ruijie Cloud accepted the keys ({ruijie.CLOUDS[found]} server). Businesses can now ask SafeNet to set up their Reyee access points.', 'success')
    return redirect(url_for('platform_reyee'))


@app.route('/platform/reyee/<int:site_id>', methods=['POST'])
@login_required
@superadmin_required
def platform_reyee_site(site_id):
    """Pick the project (in SafeNet's account) with a business's access points, then SafeNet reads it and makes the packages."""
    _check_csrf()
    site = db.get_or_404(Site, site_id)
    if not site.ruijie_managed:
        abort(404)
    group = (request.form.get('group_id') or '')[:32] or None
    problem = _ruijie_assign(site, group)
    if problem:
        flash(problem + (' Make a separate project for each place.' if 'already used' in problem else ''), 'danger')
        return redirect(url_for('platform_reyee'))
    tenant = db.session.get(Tenant, site.tenant_id)
    flash(f'"{site.name}" ({tenant.name}) uses project {site.ruijie_group_name or group}.' if group else 'Project cleared.', 'success')
    return redirect(url_for('platform_reyee'))


@app.route('/platform/reyee/match', methods=['POST'])
@login_required
@superadmin_required
def platform_reyee_match():
    """Connect every waiting business to the project its access points (serial numbers) are in."""
    _check_csrf()
    account = _platform_ruijie()
    waiting = [s for s in Site.query.filter(Site.ruijie_managed.is_(True), Site.ruijie_group_id.is_(None)).all() if _site_serials(s)]
    if not account or not waiting:
        flash('No business is waiting with a serial number.', 'info')
        return redirect(url_for('platform_reyee'))
    try:
        where = _ruijie_where(_platform_cloud(account), force=True)
    except ruijie.RuijieError as e:
        flash(f'Ruijie Cloud: {e}', 'danger')
        return redirect(url_for('platform_reyee'))
    done = [s for s in waiting if _ruijie_match(s, where)]
    problems = [s for s in waiting if s.ruijie_error and not s.ruijie_group_id]
    flash(f'{len(done)} connected by their serial numbers.' if done else
          'No waiting access point was found in your Ruijie projects yet. Add each one to a project by its serial number.',
          'success' if done else 'info')
    if problems:
        flash('Not connected: ' + '; '.join(f'{s.name}: {s.ruijie_error}' for s in problems), 'warning')
    return redirect(url_for('platform_reyee'))


@app.route('/platform/reyee/<int:site_id>/portal.zip')
@login_required
@superadmin_required
def platform_reyee_portal(site_id):
    """The business's login page for Ruijie Cloud's Custom HTML portal, for the platform admin to upload."""
    site = db.get_or_404(Site, site_id)
    tenant = db.session.get(Tenant, site.tenant_id)
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
        db.session.commit()
    name = re.sub(r'[^A-Za-z0-9]+', '-', f'{tenant.slug}-{site.name}').strip('-').lower()[:60] or 'site'
    return Response(_ruijie_portal_zip(site, tenant), mimetype='application/zip',
                    headers={'Content-Disposition': f'attachment; filename="safenet-ruijie-{name}.zip"'})


@app.route('/sites/<int:site_id>/ruijie-cloud', methods=['POST'])
@login_required
@role_required('admin')
def site_ruijie_cloud(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    action = request.form.get('action')
    back = redirect(url_for('sites_page', open=f'ruijie-{site.id}'))
    if action == 'managed':
        return _ruijie_ask_safenet(site)
    if site.ruijie_managed and not current_user.is_superadmin:
        if action == 'check':
            _ruijie_match(site)
            if site.ruijie_group_id:
                flash(tr('Your access points are connected: your project "{name}" was found in SafeNet\'s Ruijie Cloud.',
                         name=site.ruijie_group_name or site.ruijie_group_id), 'success')
            elif not site.ruijie_error:
                flash(tr('Not ready yet: SafeNet is still adding your access points.'), 'info')
            return back
        if action == 'project':                # the project is found by its serial numbers, never chosen
            abort(403)
        if action == 'save':
            abort(403)                         # SafeNet's account: no keys to change
    if action == 'remove':
        site.ruijie_cloud_url = site.ruijie_appid = site.ruijie_secret_enc = None
        site.ruijie_managed, site.ruijie_sn, site.ruijie_ssid = False, None, None
        site.ruijie_group_id = site.ruijie_group_name = site.ruijie_packages = site.ruijie_error = None
        Voucher.query.filter(Voucher.site_id == site.id, Voucher.ruijie_state.in_(('pending', 'sending'))).update({'ruijie_state': None}, synchronize_session=False)
        db.session.commit()
        flash(tr('Ruijie Cloud removed from "{site}".', site=site.name), 'success')
        return back
    if action == 'save':
        cloud_url = request.form.get('cloud', '')
        appid = request.form.get('appid', '').strip()[:128]
        secret = request.form.get('secret', '').strip()
        if cloud_url not in ruijie.CLOUDS or not appid or not (secret or site.ruijie_secret_enc):
            flash(tr('Choose the Ruijie Cloud server and enter the App ID and App secret.'), 'warning')
            return back
        try:      # the account may be on another Ruijie server than the one chosen
            found = ruijie.find_cloud(appid, secret or secretbox.decrypt(site.ruijie_secret_enc), cloud_url)
        except ruijie.RuijieError as e:
            flash(tr('Ruijie Cloud: {error}', error=str(e)), 'danger')
            return back
        if found != cloud_url:
            flash(tr('These keys belong to the {server} server, so SafeNet uses that one.', server=ruijie.CLOUDS[found]), 'info')
        site.ruijie_cloud_url, site.ruijie_appid = found, appid
        if secret:
            site.ruijie_secret_enc = secretbox.encrypt(secret)
    elif action == 'project':
        site.ruijie_group_id = request.form.get('group_id', '')[:32] or None
    elif action == 'retry':
        Voucher.query.filter(Voucher.site_id == site.id, Voucher.ruijie_state.in_(('failed', 'sending'))).update({'ruijie_state': 'pending'}, synchronize_session=False)
    elif action != 'read':
        abort(400)
    if not (site.ruijie_cloud_url and site.ruijie_appid and site.ruijie_secret_enc):
        abort(400)
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
    try:
        _ruijie_read(site, _ruijie_cloud(site))
        site.ruijie_error = None
    except ruijie.RuijieError as e:
        site.ruijie_error = str(e)[:255]
        db.session.commit()
        flash(tr('Ruijie Cloud: {error}', error=str(e)), 'danger')
        return back
    db.session.commit()
    if not site.ruijie_group_id:
        flash(tr('Connected to Ruijie Cloud. Choose the project with the access points of "{site}".', site=site.name), 'info')
    elif not _ruijie_info(site).get('packages'):
        flash(tr('Connected, but the project has no voucher packages yet. Create them in Ruijie Cloud, then press Read packages.'), 'warning')
    else:
        flash(tr('Ruijie Cloud connected: codes sold at "{site}" are now made on Ruijie Cloud too.', site=site.name), 'success')
        _ruijie_push_soon()
    return back


@app.route('/sites/<int:site_id>/omada', methods=['POST'])
@login_required
@role_required('admin')
def site_omada(site_id):
    """Save (or remove) a site's Omada Controller and test the connection."""
    _check_csrf()
    site = owned_or_404(Site, site_id)
    action = request.form.get('action')
    if action == 'remove':
        site.omada_url = site.omada_user = site.omada_password_enc = site.omada_error = None
        site.omada_checked_at, site.omada_hosted = None, False
        db.session.commit()
        flash(tr('Omada removed from "{site}".', site=site.name), 'success')
        return redirect(url_for('sites_page'))
    if action == 'hosted':
        if not _omada_hosted_available():
            abort(404)
        site.omada_hosted = True
        site.omada_url = site.omada_user = site.omada_password_enc = None
        if not site.portal_token:
            site.portal_token = secrets.token_urlsafe(12)[:16]
        try:
            _omada_controller(site).check()
            site.omada_checked_at, site.omada_error = datetime.utcnow(), None
            flash(tr("\"{site}\" now uses SafeNet's Omada Controller. Point your access points to {host} (steps below).",
                     site=site.name, host=Config.OMADA_HOSTED_HOST), 'success')
        except omada.OmadaError as e:
            site.omada_error = str(e)[:255]
            flash(tr("Saved, but SafeNet's Omada Controller did not answer: {error}", error=e), 'warning')
        db.session.commit()
        return redirect(url_for('sites_page'))
    url = (request.form.get('omada_url') or '').strip().rstrip('/')[:255]
    user = (request.form.get('omada_user') or '').strip()[:64]
    password = request.form.get('omada_password') or ''
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or not user or not (password or site.omada_password_enc):
        flash(tr('Enter the controller address (e.g. https://203.0.113.5:8043), the hotspot operator name and password.'), 'danger')
        return redirect(url_for('sites_page'))
    problem = omada.public_address_problem(url)
    if problem:
        flash(tr('Controller address not accepted: {problem}.', problem=problem), 'danger')
        return redirect(url_for('sites_page'))
    site.omada_url, site.omada_user, site.omada_hosted = url, user, False
    if password:
        site.omada_password_enc = secretbox.encrypt(password)
    site.omada_verify_tls = bool(request.form.get('omada_verify_tls'))
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
    try:
        _omada_controller(site).check()
        site.omada_checked_at, site.omada_error = datetime.utcnow(), None
        flash(tr('Connected to the Omada Controller for "{site}". Now set the portal in Omada (steps below).', site=site.name), 'success')
    except omada.OmadaError as e:
        site.omada_error = str(e)[:255]
        flash(tr('Saved, but SafeNet could not log in to the controller: {error}', error=e), 'warning')
    db.session.commit()
    return redirect(url_for('sites_page'))


# ---------------------------------------------------------------------------
# "My Wi-Fi": the guest app (a web app guests add to their home screen). It shows their time and
# data, and lets them buy more or buy for a friend. A guest is known by the voucher codes they
# added (kept on their phone as signed tokens), never by an account.
# ---------------------------------------------------------------------------
def _guest_app_link(tenant, code=None):
    return _link('guest_app', slug=tenant.slug) + (f'#code={code}' if code else '')


def _guest_token(tenant, code):
    return _tokens('guest-app').dumps({'t': tenant.id, 'c': code})


def _guest_app_tenant(slug):
    tenant = Tenant.query.filter_by(slug=slug[:64]).first()
    if tenant is None or tenant_blocked(tenant):
        abort(404)
    return tenant


def _guest_app_vouchers(tenant, tokens):
    """The vouchers behind the app's tokens (only this business's), plus the other packages the same
    phone bought for itself (not gifts), newest first."""
    codes = []
    for token in (tokens or [])[:20]:
        try:
            data = _tokens('guest-app').loads(str(token))
        except BadSignature:
            continue
        if data.get('t') == tenant.id and data.get('c') not in codes:
            codes.append(data['c'])
    vouchers = Voucher.query.filter(Voucher.tenant_id == tenant.id, Voucher.code.in_(codes)).all() if codes else []
    phones = {p.phone for p in Payment.query.filter(Payment.voucher_id.in_([v.id for v in vouchers]), Payment.gift_phone.is_(None))} if vouchers else set()
    if phones:
        mine = Payment.query.filter(Payment.tenant_id == tenant.id, Payment.phone.in_(phones), Payment.status == 'paid',
                                    Payment.gift_phone.is_(None), Payment.voucher_id.isnot(None)).order_by(Payment.id.desc()).limit(20)
        known = {v.id for v in vouchers}
        vouchers += [p.voucher for p in mine if p.voucher and p.voucher_id not in known]
    return vouchers


def _guest_voucher_json(v):
    now = datetime.utcnow()
    rows = RadAcct.query.filter_by(username=v.code)
    down, up = rows.with_entities(func.coalesce(func.sum(RadAcct.acctoutputoctets), 0),
                                  func.coalesce(func.sum(RadAcct.acctinputoctets), 0)).one()
    online = rows.filter(RadAcct.acctstoptime.is_(None),
                         func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime) >= now - timedelta(minutes=LIVE_STALE_MINUTES)).count()
    pay = Payment.query.filter_by(voucher_id=v.id).first()
    left = max(0, int((v.expires_at - now).total_seconds())) if v.expires_at else v.validity_minutes * 60
    return {'code': v.code, 'state': v.state, 'package': (pay.package_name if pay else None) or (v.plan.name if v.plan else ''),
            'validity_minutes': v.validity_minutes, 'seconds_left': left if v.state in ('active', 'unused') else 0,
            'total_seconds': v.validity_minutes * 60, 'expires': _iso(v.expires_at), 'started': _iso(v.first_used_at),
            'down': int(down), 'up': int(up), 'online': online, 'max_devices': v.max_devices or 1,
            'bought': _iso(pay.paid_at) if pay and pay.paid_at else None, 'amount': f'{pay.amount:.0f}' if pay else None,
            'site_id': v.site_id}


@app.route('/app/<slug>')
def guest_app(slug):
    tenant = _guest_app_tenant(slug)
    cfg = portal_config(tenant)
    if cfg.get('logo_version'):
        cfg['logo_url'] = url_for('portal_logo', slug=tenant.slug, v=cfg['logo_version'])
    th = portal_ui.theme(cfg)
    wanted = request.args.get('lang')
    lang = wanted if wanted in portal_ui.LANGS else request.cookies.get('sn_lang') if request.cookies.get('sn_lang') in portal_ui.LANGS else th['language']
    resp = make_response(portal_ui.app_page(th, lang, base=url_for('guest_app', slug=tenant.slug),
                                            manifest=url_for('guest_app_manifest', slug=tenant.slug),
                                            worker=url_for('guest_app_worker'), logo_base=url_for('static', filename='img/')))
    resp.headers['Cache-Control'] = 'no-cache'
    if wanted in portal_ui.LANGS:
        resp.set_cookie('sn_lang', wanted, max_age=31536000, samesite='Lax', secure=Config.SESSION_COOKIE_SECURE)
    return resp


@app.route('/app/<slug>/manifest.webmanifest')
def guest_app_manifest(slug):
    tenant = _guest_app_tenant(slug)
    th = portal_ui.theme(portal_config(tenant))
    start = url_for('guest_app', slug=tenant.slug)
    icons = [{'src': url_for('static', filename=f'img/app-{n}.png'), 'sizes': f'{n}x{n}', 'type': 'image/png', 'purpose': 'any maskable'}
             for n in (192, 512)]
    data = {'name': f"{th['name']} Wi-Fi", 'short_name': th['name'][:12], 'start_url': start, 'scope': start,
            'display': 'standalone', 'background_color': '#f1f5f9', 'theme_color': th['color'], 'icons': icons,
            'description': 'Time left, data used, buy more Wi-Fi.'}
    resp = make_response(json.dumps(data))
    resp.headers['Content-Type'] = 'application/manifest+json'
    return resp


@app.route('/app/sw.js')
def guest_app_worker():
    """Offline helper: the app opens (with the last figures it saw) even without internet."""
    resp = make_response(portal_ui.APP_WORKER_JS)
    resp.headers['Content-Type'] = 'application/javascript'
    resp.headers['Service-Worker-Allowed'] = '/app/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/app/<slug>/api/link', methods=['POST'])
def guest_app_link(slug):
    """Add a voucher code to the app: answers with a token the app keeps."""
    tenant = _guest_app_tenant(slug)
    ip_key = f'ip:{_client_ip()}'
    if _rate_limited('applink', ip_key, 10, 10):
        return jsonify(error='Too many wrong attempts. Please wait a few minutes and try again.'), 429
    code = re.sub(r'\s+', '', str((request.get_json(silent=True) or {}).get('code') or ''))[:32]
    voucher = Voucher.query.filter_by(tenant_id=tenant.id, code=code).first() if code else None
    if voucher is None or voucher.status == 'disabled':
        _rate_hit('applink', ip_key)
        return jsonify(error="That code isn't valid. Check it and try again."), 404
    return jsonify(token=_guest_token(tenant, voucher.code), voucher=_guest_voucher_json(voucher))


def _guest_app_site(tenant, data, mine):
    """The site the app sells for: the one in its link (?s=<site token>, e.g. from a Ruijie login page),
    else where the guest's codes were bought, else the main site."""
    token = str(data.get('site') or '')[:24]
    site = Site.query.filter_by(tenant_id=tenant.id, portal_token=token).first() if token else None
    if site is not None:
        _site_seen(site.id)
        return site.id
    return next((v.site_id for v in mine if v.site_id), None) or tenant_sites(tenant.id)[0].id


@app.route('/app/<slug>/api/me', methods=['POST'])
def guest_app_me(slug):
    """Everything the app shows: the guest's vouchers (current first), packages to buy, how to pay."""
    tenant = _guest_app_tenant(slug)
    data = request.get_json(silent=True) or {}
    mine = _guest_app_vouchers(tenant, data.get('tokens') or [])
    vouchers = [_guest_voucher_json(v) for v in mine]
    rank = {'active': 0, 'unused': 1, 'expired': 2, 'disabled': 3}
    vouchers.sort(key=lambda v: (rank.get(v['state'], 9), -v['seconds_left'] if v['state'] == 'active' else 0, v['bought'] or ''))
    site_id = _guest_app_site(tenant, data, mine)
    packages = _guest_packages(tenant, site_id)
    hs = _hotspot_settings(tenant)
    return jsonify(vouchers=vouchers, packages=packages, networks=payment_networks(tenant),
                   can_buy=paylib.is_ready(_tenant_account(tenant)) and bool(packages), can_gift=_sms_on(tenant),
                   support=hs['support'], name=hs['name'], tokens=[_guest_token(tenant, v['code']) for v in vouchers],
                   ruijie=db.session.get(Site, site_id).ruijie_ready)


@app.route('/app/<slug>/api/buy', methods=['POST'])
def guest_app_buy(slug):
    """Buy a package from the app, for this phone (it reconnects with it by itself) or for a friend."""
    tenant = _guest_app_tenant(slug)
    data = request.get_json(silent=True) or {}
    if _rate_limited('appbuy', f'ip:{_client_ip()}', 6, 10):
        return jsonify(error='Too many payment requests. Please wait a few minutes.'), 429
    mine = _guest_app_vouchers(tenant, data.get('tokens') or [])
    site_id = _guest_app_site(tenant, data, mine)
    package = _site_packages(Package.query.filter_by(id=data.get('package_id'), tenant_id=tenant.id, is_active=True,
                                                     show_on_portal=True), site_id).first()
    if package is None:
        return jsonify(error='Choose a package.'), 400
    gift = data.get('gift_phone') if data.get('gift') else None
    if data.get('gift') and gift is None:
        gift = ''
    mac = None
    if not gift:     # for this phone: the last device that used one of its codes
        last = RadAcct.query.filter(RadAcct.username.in_([v.code for v in mine])).order_by(RadAcct.acctstarttime.desc()).first() if mine else None
        mac = last.callingstationid if last else None
    _rate_hit('appbuy', f'ip:{_client_ip()}')
    payment, error, status = _start_purchase(tenant, site_id, package, str(data.get('phone') or ''), str(data.get('network') or '')[:16] or None,
                                             mac=mac, nas='guest-app', gift_phone=gift)
    if error:
        return jsonify(error=error), status
    return jsonify(reference=payment.reference, amount=f'{payment.charged:.0f}', currency=payment.currency, phone=payment.phone,
                   package=payment.package_name, gift_phone=payment.gift_phone or '')


RUIJIE_MAC = re.compile(r'^(?:[0-9a-fA-F]{2}[:-]?){5}[0-9a-fA-F]{2}$')


def _mac_norm(raw):
    """'06-5A-…' / '065a…' / '06:5a:…' -> '06:5a:…', else None."""
    hexes = re.sub(r'[^0-9a-fA-F]', '', str(raw or '')).lower()
    return ':'.join(hexes[i:i + 2] for i in range(0, 12, 2)) if len(hexes) == 12 else None


@app.route('/app/<slug>/api/ruijie-link', methods=['POST'])
def guest_app_ruijie_link(slug):
    """SafeNet's Reyee login page says which phone just went online with which code: the link Ruijie sends it
    to carries the phone's MAC. Then that phone's data, as Ruijie counts it, is the code's data."""
    tenant = _guest_app_tenant(slug)
    if _rate_limited('rjlink', f'ip:{_client_ip()}', 30, 10):
        return jsonify(ok=False), 429
    _rate_hit('rjlink', f'ip:{_client_ip()}')
    try:
        data = json.loads(request.get_data(as_text=True) or '{}')     # sent as text/plain (no CORS preflight)
    except ValueError:
        data = {}
    code = re.sub(r'\s+', '', str(data.get('code') or ''))[:32]
    voucher = Voucher.query.filter_by(tenant_id=tenant.id, code=code).first() if code else None
    if voucher is None:
        return jsonify(ok=False), 404
    if data.get('error'):          # the page couldn't log in with the code: why, for whoever looks into it
        fields = sorted(parse_qs(urlparse(str(data.get('page') or '')[:4000]).query))
        log.warning('ruijie login with code %s refused: %s (page fields: %s)', code, str(data['error'])[:200], ', '.join(fields)[:200])
        return jsonify(ok=True)
    found, names = [], set()
    for raw in (data.get('url'), data.get('page')):
        query = urlparse(str(raw or '')[:4000]).query
        for key, values in parse_qs(query).items():
            names.add(key)
            for value in values:
                if RUIJIE_MAC.match(value.strip()):
                    found.append((0 if 'mac' in key.lower() else 1, _mac_norm(value)))
    if not found:
        log.info('ruijie link for %s: no MAC in the login links (fields: %s)', code, ', '.join(sorted(names))[:300])
        return jsonify(ok=False)
    voucher.first_mac = sorted(found)[0][1]
    db.session.commit()
    log.info('ruijie link: code %s is on phone %s', code, voucher.first_mac)
    return jsonify(ok=True)


@app.route('/app/<slug>/api/pay/<reference>')
def guest_app_payment(slug, reference):
    tenant = _guest_app_tenant(slug)
    if not Payment.query.filter_by(reference=reference[:20], tenant_id=tenant.id, nas_identifier='guest-app').first():
        abort(404)
    payment = _refresh_payment(reference[:20])
    out = {'status': payment.status, 'message': payment.message or '', 'gift_phone': payment.gift_phone or ''}
    if payment.status == 'paid' and payment.voucher:
        out['code'] = payment.voucher.code
        out['ruijie'] = payment.voucher.ruijie_state is not None      # typed on Ruijie's login page
        out['ready'] = payment.voucher.ruijie_state not in ('pending', 'sending', 'catchup')   # made on Ruijie Cloud
        if not out['ready']:
            _ruijie_push_soon()
        if not payment.gift_phone:
            out['token'] = _guest_token(tenant, payment.voucher.code)
    return jsonify(out)


@app.route('/portal/logo/<slug>')
def portal_logo(slug):
    return _logo_response(Tenant.query.filter_by(slug=slug[:64]).first())


LOGO_TYPES = ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'))
MAX_LOGO_BYTES = 300 * 1024


def _logo_type(data):
    for magic, kind in LOGO_TYPES:
        if data.startswith(magic):
            return kind
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


@app.route('/settings/portal', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def portal_settings():
    tenant = current_tenant()
    form = PortalSettingsForm(color=tenant.portal_color or portal_ui.DEFAULT_COLOR, style=tenant.portal_style or 'gradient',
                              title=tenant.portal_title, message=tenant.portal_message,
                              language=tenant.portal_language or 'en', show_voucher=tenant.portal_show_voucher,
                              show_packages=tenant.portal_show_packages, package_layout=tenant.portal_package_layout or 'list')
    if form.validate_on_submit():
        upload = form.logo.data
        if upload and getattr(upload, 'filename', ''):
            data = upload.read(MAX_LOGO_BYTES + 1)
            kind = _logo_type(data)
            if len(data) > MAX_LOGO_BYTES or not kind:
                flash(tr('The logo must be a PNG, JPG or WebP image of at most 300 KB.'), 'danger')
                return redirect(url_for('portal_settings'))
            tenant.portal_logo, tenant.portal_logo_type, tenant.portal_logo_at = data, kind, datetime.utcnow()
        elif form.remove_logo.data:
            tenant.portal_logo = tenant.portal_logo_type = tenant.portal_logo_at = None
        tenant.portal_color = form.color.data.upper()
        tenant.portal_style = form.style.data
        tenant.portal_title = (form.title.data or '').strip() or None
        tenant.portal_message = (form.message.data or '').strip() or None
        tenant.portal_language = form.language.data
        tenant.portal_show_voucher = form.show_voucher.data
        tenant.portal_show_packages = form.show_packages.data
        tenant.portal_package_layout = form.package_layout.data
        db.session.commit()
        flash(tr('Captive portal saved. Gateways pick up the changes within 5 minutes.'), 'success')
        return redirect(url_for('portal_settings'))
    return render_template('portal_settings.html', form=form, has_logo=bool(tenant.portal_logo_at),
                           logo_url=url_for('portal_logo', slug=tenant.slug, v=int(tenant.portal_logo_at.timestamp()))
                           if tenant.portal_logo_at else None,
                           preview_base=url_for('portal', t=tenant.slug, preview=1),
                           preview_sites=[(site, _site_equipment(site, main.id)) for main in [tenant_sites(tenant.id)[0]]
                                          for site in tenant_sites(tenant.id)],
                           equipment=EQUIPMENT, payments_ready=paylib.is_ready(_tenant_account(tenant)), current_site=current_site(),
                           sms_on=_sms_on(tenant), sms_price=Config.SMS_PRICE,
                           package_count=scoped(Package).filter_by(is_active=True, show_on_portal=True).count(),
                           hotspot_name=_hotspot_settings(tenant)['name'], app_url=_guest_app_link(tenant),
                           trial_minutes=[(m, format_minutes(m)) for m in GUEST_TRIAL_MINUTES], trial=tenant,
                           trial_sites=tenant_sites(tenant.id),
                           plans=scoped(Plan).filter_by(is_active=True).order_by(Plan.name).all(),
                           trial_stats=_free_trial_stats(tenant.id))


GUEST_TRIAL_BATCH = 'Free trial button'
GUEST_TRIAL_MINUTES = (15, 30, 60, 120, 240, 1440)


def _guest_trial(tenant, site=None):
    """The "Try free" offer on the login page at this site: {'minutes': n, 'every': ...}, or None when it's off
    (for the business, or for this site)."""
    if tenant is None or not tenant.guest_trial_minutes or (site is not None and site.guest_trial_off):
        return None
    return {'minutes': tenant.guest_trial_minutes, 'every': tenant.guest_trial_every}


def _guest_trial_problem(tenant, mac, site=None):
    """Why this phone can't have the free trial now (at this site), or None."""
    device = _mac_key(mac)
    if not _guest_trial(tenant, site):
        return "Free trial isn't available here."
    if not device:
        return 'Please connect to the Wi-Fi again and open any website to get the free trial.'
    if tenant.guest_trial_who == 'new':
        paid = any(_mac_key(m) == device for (m,) in db.session.query(Payment.client_mac).filter(
            Payment.tenant_id == tenant.id, Payment.status == 'paid', Payment.client_mac.isnot(None)))
        used = Voucher.query.filter(Voucher.tenant_id == tenant.id, Voucher.first_mac == device,
                                    Voucher.is_free.is_(False)).first()
        if paid or used:
            return 'The free trial is for new customers. Choose a package to connect.'
    trials = Voucher.query.filter(Voucher.tenant_id == tenant.id, Voucher.first_mac == device, Voucher.is_free.is_(True))
    if tenant.guest_trial_every == 'day':
        if trials.filter(Voucher.created_at >= datetime.utcnow() - timedelta(hours=24)).first():
            return 'This phone already had its free trial today. Come back tomorrow, or choose a package.'
    elif trials.first():
        return 'This phone has already had a free trial. Choose a package to keep browsing.'
    return None


def _guest_trial_code(tenant, site, mac):
    """A free code for this phone (the caller checked _guest_trial_problem). Commits."""
    plan = db.session.get(Plan, tenant.guest_trial_plan_id) if tenant.guest_trial_plan_id else None
    voucher = _create_vouchers(1, plan if plan is not None and plan.tenant_id == tenant.id else None, tenant.guest_trial_minutes,
                               None, GUEST_TRIAL_BATCH, tenant=tenant.id, is_free=True, site_id=site.id if site else None)[0]
    voucher.first_mac = _mac_key(mac)
    db.session.commit()
    log.info('free trial: %s for %s (%s min)', voucher.code, voucher.first_mac, tenant.guest_trial_minutes)
    return voucher.code


@app.route('/settings/free-trial', methods=['POST'])
@login_required
@role_required('admin')
def guest_trial_settings():
    _check_csrf()
    tenant = current_tenant()
    minutes = request.form.get('minutes', type=int) or 0
    tenant.guest_trial_minutes = minutes if minutes in GUEST_TRIAL_MINUTES else 0
    plan = scoped(Plan).filter_by(id=request.form.get('plan_id', type=int)).first()
    tenant.guest_trial_plan_id = plan.id if plan else None
    tenant.guest_trial_who = 'all' if request.form.get('who') == 'all' else 'new'
    chosen = set(request.form.getlist('sites', type=int))
    for site in tenant_sites(tenant.id):
        site.guest_trial_off = site.id not in chosen
    tenant.guest_trial_every = 'day' if request.form.get('every') == 'day' else 'once'
    db.session.commit()
    flash(tr('Free trial button switched on: {d} free.', d=format_minutes(tenant.guest_trial_minutes)) if tenant.guest_trial_minutes
          else tr('Free trial button switched off.'), 'success')
    return redirect(url_for('portal_settings') + '#trial')


@app.route('/settings/portal/poster')
@login_required
@role_required('staff')
def guest_app_poster():
    """A printable A4 poster: 'Scan to get our Wi-Fi app' with the business's QR code."""
    tenant = current_tenant()
    cfg = portal_config(tenant)
    return render_template('guest_app_poster.html', name=_hotspot_settings(tenant)['name'], app_url=_guest_app_link(tenant),
                           color=portal_ui.theme(cfg)['color'], support=_hotspot_settings(tenant)['support'],
                           logo_url=url_for('portal_logo', slug=tenant.slug, v=cfg['logo_version']) if cfg.get('logo_version') else None)

# Packages (sold on the captive portal)
def _minutes_from(value, unit):
    return value * {'minutes': 1, 'hours': 60, 'days': 1440}[unit]


def _split_minutes(minutes):
    for unit, size in (('days', 1440), ('hours', 60)):
        if minutes % size == 0:
            return minutes // size, unit
    return minutes, 'minutes'


@app.route('/packages')
@login_required
@role_required('admin')
def packages():
    items = scoped(Package).order_by(Package.sort_order, Package.price).all()
    return render_template('packages/list.html', packages=items,
                           clickpesa_ready=paylib.is_ready(_tenant_account(current_tenant())),
                           portal_api_ready=bool(scoped(Gateway).filter_by(is_active=True).count() or Config.PORTAL_API_KEY))


def _package_form():
    form = PackageForm()
    form.plan_id.choices = [(0, tr('-- No speed limit --'))] + [(p.id, p.name) for p in scoped(Plan).filter_by(is_active=True).all()]
    return form


def _fill_package(package, form):
    package.name = form.name.data.strip()
    package.description = (form.description.data or '').strip() or None
    package.plan_id = form.plan_id.data or None
    package.price = Decimal(form.price.data.strip())
    package.validity_minutes = _minutes_from(form.validity_value.data, form.validity_unit.data)
    package.max_devices = form.max_devices.data
    package.sort_order = form.sort_order.data or 0
    package.is_active = form.is_active.data
    package.show_on_portal = form.show_on_portal.data


@app.route('/packages/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_package():
    form = _package_form()
    if form.validate_on_submit():
        package = Package(tenant_id=tenant_id(), currency=current_tenant().currency)
        _fill_package(package, form)
        db.session.add(package)
        db.session.commit()
        _ruijie_refresh_soon(package)
        flash(tr('Package "{name}" created.', name=package.name), 'success')
        return redirect(url_for('packages'))
    return render_template('packages/form.html', form=form, title=tr('New Package'))


@app.route('/packages/<int:package_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def edit_package(package_id):
    package = owned_or_404(Package, package_id)
    form = _package_form()
    if request.method == 'GET':
        form.process(obj=package)
        form.plan_id.data = package.plan_id or 0
        form.price.data = f'{package.price:.0f}' if package.price == int(package.price) else str(package.price)
        form.validity_value.data, form.validity_unit.data = _split_minutes(package.validity_minutes)
    if form.validate_on_submit():
        _fill_package(package, form)
        db.session.commit()
        _ruijie_refresh_soon(package)
        flash(tr('Package "{name}" updated.', name=package.name), 'success')
        return redirect(url_for('packages'))
    return render_template('packages/form.html', form=form, title=tr('Edit Package'), package=package)


@app.route('/packages/<int:package_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_package(package_id):
    _check_csrf()
    package = owned_or_404(Package, package_id)
    name = package.name
    db.session.delete(package)
    db.session.commit()
    flash(tr('Package "{name}" deleted. Past payments keep their records.', name=name), 'success')
    return redirect(url_for('packages'))


# ---------------------------------------------------------------------------
# Offers: promotions on packages (extra free time and/or a discount)
# ---------------------------------------------------------------------------
def _server_offset():
    """Server local time (TZ, East Africa) minus UTC, to whole minutes."""
    return timedelta(minutes=round((datetime.now() - datetime.utcnow()).total_seconds() / 60))


def _viewer_zone():
    """The timezone of the person looking (their browser sets the sn_tz cookie; the app can send X-Timezone),
    or None when it isn't known. Times are kept in UTC and shown in this zone."""
    if not has_request_context():
        return None
    if 'viewer_zone' not in g:
        zone = None
        name = (request.headers.get('X-Timezone') or request.cookies.get('sn_tz') or '').strip()
        if 0 < len(name) <= 64 and re.fullmatch(r'[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*', name):
            try:
                zone = ZoneInfo(name)
            except Exception:              # unknown name, or no timezone data on this machine
                zone = None
        g.viewer_zone = zone
    return g.viewer_zone


def _local_offset():
    """Local time minus UTC, to whole minutes, for the person looking (their timezone; else the minutes offset the app
    sends in X-UTC-Offset; else the server's, East Africa): dates are typed and shown in local time."""
    zone = _viewer_zone()
    if zone is not None:
        off = zone.utcoffset(datetime.utcnow())
        return timedelta(minutes=round(off.total_seconds() / 60))
    if has_request_context():
        minutes = request.headers.get('X-UTC-Offset', type=int)
        if minutes is not None and -14 * 60 <= minutes <= 14 * 60:
            return timedelta(minutes=minutes)
    return _server_offset()


def local_time(dt, fmt='%Y-%m-%d %H:%M'):
    """Template filter: a UTC time from the database in the viewer's local time, formatted."""
    if not dt:
        return ''
    if not isinstance(dt, datetime):               # a plain date has no time of day to move
        return dt.strftime(fmt)
    zone = _viewer_zone()
    local = dt.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None) if zone else dt + _local_offset()
    return local.strftime(fmt)


def _offer_from_form(offer, f=None):
    """Fill an offer from the form (or the mobile app's fields). Returns a problem in words, or None."""
    f = request.form if f is None else f
    name = (f.get('name') or '').strip()[:80]
    package_id = f.get('package_id', type=int) or None
    site_id = f.get('site_id', type=int) or None
    bonus_value = f.get('bonus_value', type=int) or 0
    bonus = bonus_value * {'days': 1440, 'hours': 60}.get(f.get('bonus_unit'), 1440)
    discount = f.get('discount_percent', type=int) or 0
    parse = lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M') if x else None
    try:
        offset = _local_offset()
        starts, ends = parse(f.get('starts_at')), parse(f.get('ends_at'))
        starts, ends = (starts - offset if starts else None), (ends - offset if ends else None)
    except ValueError:
        return tr('Check the dates.')
    if not name:
        return tr('Give the offer a name guests will see, e.g. "Buy 3 days, get 1 day free".')
    if package_id and not scoped(Package).filter_by(id=package_id).first():
        return tr('Choose a package.')
    if site_id and not any(x.id == site_id for x in tenant_sites()):
        return tr('Choose a site.')
    if not 0 <= bonus <= 366 * 1440 or not 0 <= discount <= 90:
        return tr('Extra time can be up to 366 days and the discount up to 90%.')
    if not bonus and not discount:
        return tr('Give extra time, a discount, or both.')
    if starts and ends and ends <= starts:
        return tr('The offer must end after it starts.')
    offer.name, offer.package_id, offer.site_id = name, package_id, site_id
    offer.bonus_minutes, offer.discount_percent, offer.starts_at, offer.ends_at = bonus, discount, starts, ends
    offer.is_active = bool(f.get('is_active'))
    return None


def _offer_page(offer, title):
    offset = _local_offset()
    local = lambda d: (d + offset).strftime('%Y-%m-%dT%H:%M') if d else ''
    days = (offer.bonus_minutes or 0) % 1440 == 0
    return render_template('offers/form.html', offer=offer, title=title, sites=tenant_sites(),
                           packages=scoped(Package).filter_by(is_active=True).order_by(Package.sort_order, Package.price).all(),
                           bonus_value=(offer.bonus_minutes or 0) // (1440 if days else 60), bonus_unit='days' if days else 'hours',
                           starts_local=local(offer.starts_at), ends_local=local(offer.ends_at), currency=current_tenant().currency)


@app.route('/offers')
@login_required
@role_required('admin')
def offers():
    items = scoped(Offer).order_by(Offer.id.desc()).all()
    sold = dict(db.session.query(Payment.offer_id, func.count(Payment.id)).filter(
        Payment.tenant_id == tenant_id(), Payment.status == 'paid', Payment.offer_id.isnot(None)).group_by(Payment.offer_id))
    return render_template('offers/list.html', offers=items, sold=sold, now=datetime.utcnow(),
                           offset=_local_offset(), sms_ready=sms_is_configured())


@app.route('/offers/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_offer():
    offer = Offer(tenant_id=tenant_id(), is_active=True, bonus_minutes=1440)
    if request.method == 'POST':
        _check_csrf()
        problem = _offer_from_form(offer)
        if problem:
            flash(problem, 'danger')
            return _offer_page(offer, tr('New offer'))
        db.session.add(offer)
        db.session.commit()
        _ruijie_refresh_soon(offer)          # Reyee: a package for the longer time
        flash(tr('Offer "{name}" saved.', name=offer.name), 'success')
        return redirect(url_for('offers'))
    return _offer_page(offer, tr('New offer'))


@app.route('/offers/<int:offer_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def edit_offer(offer_id):
    offer = owned_or_404(Offer, offer_id)
    if request.method == 'POST':
        _check_csrf()
        problem = _offer_from_form(offer)
        if problem:
            db.session.rollback()
            flash(problem, 'danger')
            return redirect(url_for('edit_offer', offer_id=offer_id))
        db.session.commit()
        _ruijie_refresh_soon(offer)
        flash(tr('Offer "{name}" saved.', name=offer.name), 'success')
        return redirect(url_for('offers'))
    return _offer_page(offer, tr('Edit offer'))


@app.route('/offers/<int:offer_id>/toggle', methods=['POST'])
@login_required
@role_required('admin')
def toggle_offer(offer_id):
    _check_csrf()
    offer = owned_or_404(Offer, offer_id)
    offer.is_active = not offer.is_active
    db.session.commit()
    flash(tr('Offer "{name}" is on.', name=offer.name) if offer.is_active else tr('Offer "{name}" is off.', name=offer.name), 'success')
    return redirect(url_for('offers'))


@app.route('/offers/<int:offer_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_offer(offer_id):
    _check_csrf()
    offer = owned_or_404(Offer, offer_id)
    name = offer.name
    Payment.query.filter_by(offer_id=offer.id).update({'offer_id': None}, synchronize_session=False)    # they keep its name
    db.session.delete(offer)
    db.session.commit()
    flash(tr('Offer "{name}" deleted.', name=name), 'success')
    return redirect(url_for('offers'))


# Offers by SMS to customers (phones that paid before)
OFFER_SMS_MAX_TEXT = 300          # what the owner writes; the business name and the stop link are added
OFFER_SMS_MAX_PHONES = 3000       # per send
OFFER_SMS_DAYS = (30, 90, 365)
_TOKEN_CHARS = 'abcdefghijkmnpqrstuvwxyz23456789'


def _stop_link(token):
    return f'{Config.PUBLIC_URL}/stop/{token}'


def _offer_sms_text(tenant, text, token):
    """The SMS a customer gets: who it's from, the owner's words, and how to stop."""
    return f'{tenant.name}: {text.strip()} Stop: {_stop_link(token)}'


CUSTOMER_STATES = ('active', 'idle')       # has time left now / doesn't
CUSTOMER_QUIET = (7, 14, 30, 60)           # hasn't bought for N days


def _active_phones(tenant_id):
    """Phones whose code (bought by or for them) still has time left."""
    now = datetime.utcnow()
    rows = db.session.query(Payment.phone, Payment.gift_phone).join(Voucher, Voucher.id == Payment.voucher_id).filter(
        Payment.tenant_id == tenant_id, Payment.status == 'paid', Voucher.status != 'disabled',
        or_(Voucher.expires_at > now, Voucher.status == 'unused')).all()
    return {_normalize_tz_phone(g or p or '') for p, g in rows} - {None}


def _running_phones(tenant_id):
    """Phones with a code whose time is running now (used, not expired): "Has time left". The others in
    _active_phones only hold paid codes not used yet (their time starts at the first login): "Not used yet"."""
    now = datetime.utcnow()
    rows = db.session.query(Payment.phone, Payment.gift_phone).join(Voucher, Voucher.id == Payment.voucher_id).filter(
        Payment.tenant_id == tenant_id, Payment.status == 'paid', Voucher.status == 'active', Voucher.expires_at > now).all()
    return {_normalize_tz_phone(g or p or '') for p, g in rows} - {None}


def _last_vouchers(tenant_id, phones):
    """Each phone's latest paid code (bought by it or for it): {phone: Voucher}."""
    if not phones:
        return {}
    tails = [p[3:] for p in phones]
    conds = [Payment.phone.in_(list(phones)), Payment.gift_phone.in_(list(phones))] + \
            [Payment.phone.like(f'%{t}') for t in tails] + [Payment.gift_phone.like(f'%{t}') for t in tails]
    out = {}
    rows = db.session.query(Payment, Voucher).join(Voucher, Voucher.id == Payment.voucher_id).filter(
        Payment.tenant_id == tenant_id, Payment.status == 'paid', or_(*conds)).order_by(Payment.paid_at.desc(), Payment.id.desc())
    for p, v in rows:
        n = _normalize_tz_phone(p.gift_phone or p.phone or '')
        if n in phones and n not in out:
            out[n] = v
    return out


def _customer_phones(tenant, site_id=None, days=None, tag=None, state=None, quiet=None, ids=None):
    """Phones of a business's customers matching the choices: bought at a site, bought in the last `days`,
    tagged, with time left now or not, or not bought for `quiet` days; or exactly the customers `ids`."""
    if ids:
        return {c.phone for c in SmsContact.query.filter(SmsContact.tenant_id == tenant.id, SmsContact.id.in_(ids))}
    q = db.session.query(Payment.phone).filter(Payment.tenant_id == tenant.id, Payment.status == 'paid')
    if site_id:
        q = q.filter(Payment.site_id == site_id)
    if days:
        q = q.filter(Payment.paid_at >= datetime.utcnow() - timedelta(days=days))
    phones = {n for n in (_normalize_tz_phone(p or '') for (p,) in q.distinct()) if n}
    if quiet:
        cutoff = datetime.utcnow() - timedelta(days=quiet)
        recent_buyers = {_normalize_tz_phone(p or '') for (p,) in db.session.query(Payment.phone).filter(
            Payment.tenant_id == tenant.id, Payment.status == 'paid', Payment.paid_at >= cutoff).distinct()}
        phones -= recent_buyers
    if tag:
        like = f'%{tag.strip()}%'
        tagged = {c.phone for c in SmsContact.query.filter(SmsContact.tenant_id == tenant.id, SmsContact.tags.ilike(like))
                  if tag.strip().lower() in [t.lower() for t in c.tag_list]}
        phones &= tagged
    if state in CUSTOMER_STATES:
        active = _active_phones(tenant.id)
        phones = phones & active if state == 'active' else phones - active
    return phones


def _offer_sms_audience(tenant, site_id=None, days=None, tag=None, state=None, quiet=None, ids=None):
    """(phones to send to, how many said stop, how many got an offer in the last 24 hours) for a business."""
    phones = _customer_phones(tenant, site_id, days, tag, state, quiet, ids)
    stopped = {p for (p,) in db.session.query(SmsContact.phone).filter(SmsContact.tenant_id == tenant.id,
                                                                       SmsContact.stopped_at.isnot(None))}
    recent = {p for (p,) in db.session.query(SmsCharge.phone).filter(
        SmsCharge.tenant_id == tenant.id, SmsCharge.kind.in_(('offer', 'notice')), SmsCharge.created_at >= datetime.utcnow() - timedelta(hours=24))}
    send = sorted(phones - stopped - recent)
    return send, len(phones & stopped), len((phones - stopped) & recent)


def _tenant_tags(tenant_id):
    tags = set()
    for (t,) in db.session.query(SmsContact.tags).filter(SmsContact.tenant_id == tenant_id, SmsContact.tags.isnot(None)):
        tags |= {x.strip() for x in (t or '').split(',') if x.strip()}
    return sorted(tags, key=str.lower)


def _sms_contacts(tenant_id, phones):
    """{phone: token} for these customers, making the ones that don't exist yet. Caller commits."""
    have = {c.phone: c.token for c in SmsContact.query.filter(SmsContact.tenant_id == tenant_id, SmsContact.phone.in_(phones))} if phones else {}
    for phone in phones:
        if phone not in have:
            while True:
                token = ''.join(secrets.choice(_TOKEN_CHARS) for _ in range(7))
                if not SmsContact.query.filter_by(token=token).first():
                    break
            db.session.add(SmsContact(tenant_id=tenant_id, phone=phone, token=token))
            have[phone] = token
    return have


def _send_offer_campaign(campaign_id, targets):
    """Background: send each SMS one after another; only SMS the gateway accepted are charged.
    targets: (phone, text), or (phone, template, voucher id) for a code that must be on Ruijie Cloud first:
    the text is made from the template ({code}) once the code is final, and left out if Ruijie refused it."""
    from sms import send_sms
    with app.app_context():
        waiting = [t[2] for t in targets if len(t) > 2]
        until = time.time() + 15 * 60
        while waiting and time.time() < until:          # Reyee codes: sent to Ruijie Cloud first (their code may change)
            if not Voucher.query.filter(Voucher.id.in_(waiting), Voucher.ruijie_state.in_(('pending', 'sending', 'catchup'))).count():
                break
            try:
                _ruijie_push_due()
            except Exception:
                db.session.rollback()
            time.sleep(0 if app.config.get('TESTING') else 20)
        final = []
        for t in targets:
            if len(t) == 2:
                final.append(t)
                continue
            v = db.session.get(Voucher, t[2])
            if v is not None and v.ruijie_state in (None, 'ok'):
                final.append((t[0], t[1].replace('{code}', v.code)))
            else:
                log.warning('outage SMS %s: code %s is not on Ruijie Cloud, not sent', campaign_id, v.code if v else t[2])
        targets = final
        campaign = db.session.get(SmsCampaign, campaign_id)
        tenant = db.session.get(Tenant, campaign.tenant_id)
        method = 'balance' if tenant.payment_mode == 'platform' else 'bill'
        price = Decimal(campaign.parts * Config.SMS_PRICE)
        sent = 0
        try:
            for i, (phone, text) in enumerate(targets, 1):
                if send_sms(phone, text, f'offer-{campaign_id}'):
                    sent += 1
                    db.session.add(SmsCharge(tenant_id=tenant.id, site_id=campaign.site_id, phone=phone, kind=campaign.kind or 'offer',
                                             parts=campaign.parts, amount=price, method=method, campaign_id=campaign_id))
                if i % 20 == 0 or i == len(targets):
                    campaign.sent, campaign.amount = sent, price * sent
                    db.session.commit()
        except Exception:
            db.session.rollback()
            log.exception('offer SMS %s stopped', campaign_id)
            campaign = db.session.get(SmsCampaign, campaign_id)
        campaign.status = 'done'
        db.session.commit()


def _offer_suggestions(tenant, items):
    """A ready message for each offer, in the owner's language (they can change it)."""
    sw = getattr(current_user, 'language', None) == 'sw'
    out = {}
    for o in items:
        bits = []
        if o.package:
            price, mins = o.terms(o.package)
            bits.append(f'{o.package.name} {o.package.currency} {price:,.0f}')
        until = (o.ends_at + _local_offset()).strftime('%d/%m') if o.ends_at else None
        if sw:
            text = f'Ofa: {o.name}.' + (f' {bits[0]}.' if bits else '') + (f' Hadi {until}.' if until else '') + ' Nunua kwenye ukurasa wa Wi-Fi.'
        else:
            text = f'Offer: {o.name}.' + (f' {bits[0]}.' if bits else '') + (f' Until {until}.' if until else '') + ' Buy on the Wi-Fi login page.'
        out[o.id] = text
    return out


@app.route('/offers/sms', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def offer_sms():
    tenant = current_tenant()
    sites = tenant_sites()
    live_offers = [o for o in scoped(Offer).order_by(Offer.id.desc()).all() if o.is_active and (o.ends_at is None or o.ends_at > datetime.utcnow())]
    f = request.form if request.method == 'POST' else request.args
    text = (f.get('text') or '').strip()
    offer_id = request.values.get('offer', type=int)
    suggestions = _offer_suggestions(tenant, live_offers)
    if not text and offer_id in suggestions:
        text = suggestions[offer_id]
    site_id = f.get('site_id', type=int) or None
    if site_id and not any(x.id == site_id for x in sites):
        site_id = None
    days = f.get('days', type=int)
    days = days if days in OFFER_SMS_DAYS else None
    tag = (f.get('tag') or '').strip()[:40] or None
    state = f.get('state') if f.get('state') in CUSTOMER_STATES else None
    quiet = f.get('quiet', type=int)
    quiet = quiet if quiet in CUSTOMER_QUIET else None
    ids = sorted({int(x) for x in request.values.getlist('cid') if x.isdigit()})[:OFFER_SMS_MAX_PHONES]   # picked on Customers
    phones, stopped, recent = _offer_sms_audience(tenant, site_id, days, tag, state, quiet, ids)
    audience = phones
    choice = f'{site_id or ""}-{days or ""}-{tag or ""}-{state or ""}-{quiet or ""}-{len(ids)}'
    if request.form.get('picking') == choice:     # the owner ticked who gets it (for these choices)
        ticked = set(request.form.getlist('phone'))
        phones = [p for p in audience if p in ticked]
    sample = _offer_sms_text(tenant, text or '…', 'abcdefg')
    parts = sms_parts(sample)
    cost = Decimal(len(phones) * parts * Config.SMS_PRICE)
    balance = tenant_balance(tenant.id)[0] if tenant.payment_mode == 'platform' else None
    sending = SmsCampaign.query.filter(SmsCampaign.tenant_id == tenant.id, SmsCampaign.status == 'sending',
                                       SmsCampaign.created_at >= datetime.utcnow() - timedelta(hours=2)).first()
    preview = False
    if request.method == 'POST':
        _check_csrf()
        problem = None
        if not sms_is_configured():
            problem = tr('SMS is not available right now. Contact SafeNet.')
        elif not text:
            problem = tr('Write the message.')
        elif len(text) > OFFER_SMS_MAX_TEXT:
            problem = tr('The message can be up to {n} characters.', n=OFFER_SMS_MAX_TEXT)
        elif not phones:
            problem = tr('No customers to send to: nobody has paid yet with these choices, or they all got an offer in the last 24 hours.')
        elif len(phones) > OFFER_SMS_MAX_PHONES:
            problem = tr('Up to {n} customers per send: choose one site or fewer days.', n=OFFER_SMS_MAX_PHONES)
        elif balance is not None and cost > balance:
            problem = tr('Your SafeNet Pay balance ({cur} {balance}) is less than the cost ({cur} {cost}).', cur=tenant.currency or 'TZS',
                         balance=f'{balance:,.0f}', cost=f'{cost:,.0f}')
        elif sending:
            problem = tr('Your last offer is still being sent. Try again when it has finished.')
        if problem:
            flash(problem, 'danger')
        elif request.form.get('action') != 'send':
            preview = True
        else:
            tokens = _sms_contacts(tenant.id, phones)
            campaign = SmsCampaign(tenant_id=tenant.id, site_id=site_id, offer_id=offer_id if offer_id in suggestions else None,
                                   kind='offer' if offer_id in suggestions else 'notice',
                                   text=text, days=days, recipients=len(phones), parts=parts, status='sending',
                                   created_by_id=current_user.id)
            db.session.add(campaign)
            db.session.commit()
            targets = [(p, _offer_sms_text(tenant, text, tokens[p])) for p in phones]
            threading.Thread(target=_send_offer_campaign, args=(campaign.id, targets), daemon=True).start()
            log.info('tenant %s: offer SMS %s to %d customers', tenant.id, campaign.id, len(phones))
            flash(tr('Sending your offer to {n} customers. It takes a few minutes; the list below shows how many have gone.', n=len(phones)) + ' '
                  + (tr('Up to {cur} {cost} is taken from your SafeNet Pay balance (only SMS that go out).', cur=tenant.currency or 'TZS', cost=f'{cost:,.0f}')
                     if balance is not None else
                     tr('Up to {cur} {cost} is added to your next SafeNet bill (only SMS that go out).', cur=tenant.currency or 'TZS', cost=f'{cost:,.0f}')), 'success')
            return redirect(url_for('offer_sms'))
    history = SmsCampaign.query.filter_by(tenant_id=tenant.id).order_by(SmsCampaign.id.desc()).limit(20).all()
    stopped_total = SmsContact.query.filter(SmsContact.tenant_id == tenant.id, SmsContact.stopped_at.isnot(None)).count()
    return render_template('offers/sms.html', text=text, site_id=site_id, days=days, sites=sites, offers=live_offers,
                           offer_id=offer_id, suggestions=suggestions, phones=len(phones), stopped=stopped, recent=recent,
                           audience=audience if len(audience) <= 500 else [], picked=set(phones), choice=choice,
                           tag=tag, state=state, quiet=quiet, ids=ids, quiet_choices=CUSTOMER_QUIET, all_tags=_tenant_tags(tenant.id),
                           names={c.phone: c.name for c in SmsContact.query.filter(SmsContact.tenant_id == tenant.id,
                                                                                   SmsContact.name.isnot(None))},
                           parts=parts, cost=cost, balance=balance, sample=_offer_sms_text(tenant, text, 'abcdefg') if text else '',
                           preview=preview, history=history, stopped_total=stopped_total, sms_ready=sms_is_configured(),
                           price=Config.SMS_PRICE, currency=tenant.currency or 'TZS', max_text=OFFER_SMS_MAX_TEXT,
                           day_choices=OFFER_SMS_DAYS, offset=_local_offset(), now=datetime.utcnow(),
                           prefix=f'{tenant.name}: ', suffix=f' Stop: {_stop_link("abcdefg")}')


# Customers: everyone who paid a business (added automatically), to look up, tag and send SMS to
@app.route('/customers')
@login_required
@role_required('admin')
def customers():
    tenant = current_tenant()
    a = request.args
    site_id = a.get('site_id', type=int) or None
    days = a.get('days', type=int) if a.get('days', type=int) in OFFER_SMS_DAYS else None
    tag = (a.get('tag') or '').strip()[:40] or None
    state = a.get('state') if a.get('state') in CUSTOMER_STATES else None
    quiet = a.get('quiet', type=int) if a.get('quiet', type=int) in CUSTOMER_QUIET else None
    search = (a.get('q') or '').strip()[:40]
    q = SmsContact.query.filter(SmsContact.tenant_id == tenant.id)
    if any((site_id, days, tag, state, quiet)):
        q = q.filter(SmsContact.phone.in_(list(_customer_phones(tenant, site_id, days, tag, state, quiet)) or ['-']))
    if search:
        digits = re.sub(r'\D', '', search)
        conds = [SmsContact.name.ilike(f'%{search}%'), SmsContact.tags.ilike(f'%{search}%')]
        if len(digits) >= 3:
            conds.append(SmsContact.phone.like(f'%{digits.lstrip("0")}%'))
        q = q.filter(or_(*conds))
    total = q.count()
    page = q.order_by(SmsContact.last_paid_at.is_(None), SmsContact.last_paid_at.desc(), SmsContact.id.desc()).paginate(
        page=a.get('page', 1, type=int), per_page=50, error_out=False)
    active = _active_phones(tenant.id)
    running = _running_phones(tenant.id)
    last = _last_vouchers(tenant.id, {c.phone for c in page.items})
    return render_template('customers/list.html', page=page, running=running, last=last, total=total, sites=tenant_sites(), site_id=site_id, days=days, tag=tag,
                           state=state, quiet=quiet, search=search, day_choices=OFFER_SMS_DAYS, quiet_choices=CUSTOMER_QUIET,
                           all_tags=_tenant_tags(tenant.id), active=active, currency=tenant.currency or 'TZS', offset=_local_offset(),
                           sms_ready=sms_is_configured(),
                           filters={k: v for k, v in (('site_id', site_id), ('days', days), ('tag', tag), ('state', state), ('quiet', quiet)) if v},
                           everyone=SmsContact.query.filter_by(tenant_id=tenant.id).count())


@app.route('/customers/<int:cid>', methods=['POST'])
@login_required
@role_required('admin')
def edit_customer(cid):
    _check_csrf()
    contact = owned_or_404(SmsContact, cid)
    contact.name = re.sub(r'\s+', ' ', request.form.get('name') or '').strip()[:80] or None
    tags = [t.strip()[:30] for t in (request.form.get('tags') or '').split(',') if t.strip()]
    contact.tags = ', '.join(dict.fromkeys(tags))[:160] or None
    contact.note = (request.form.get('note') or '').strip()[:255] or None
    db.session.commit()
    flash(tr('Customer {phone} saved.', phone=contact.local_phone), 'success')
    return redirect(request.form.get('back') or url_for('customers'))


# Outages: give guests the time they lost when a site's internet was down
OUTAGE_MAX_DAYS = 7


def _outage_affected(tenant, site, starts, ends):
    """Codes of a site that were running during [starts, ends) and not made up for already: [(voucher, lost minutes, phone)]."""
    done = {vid for (vid,) in db.session.query(OutageCredit.voucher_id).join(Outage).filter(
        Outage.tenant_id == tenant.id, Outage.site_id == site.id, Outage.starts_at < ends, Outage.ends_at > starts)}
    rows = Voucher.query.filter(Voucher.tenant_id == tenant.id, Voucher.site_id == site.id, Voucher.first_used_at.isnot(None),
                                Voucher.expires_at.isnot(None), Voucher.first_used_at < ends, Voucher.expires_at > starts,
                                Voucher.status != 'disabled').order_by(Voucher.first_used_at).all()
    phones = {}
    for p in Payment.query.filter(Payment.voucher_id.in_([v.id for v in rows]), Payment.status == 'paid').all() if rows else []:
        phones[p.voucher_id] = p.gift_phone or p.phone
    out = []
    for v in rows:
        if v.id in done:
            continue
        lost = math.ceil((min(ends, v.expires_at) - max(starts, v.first_used_at)).total_seconds() / 60)
        if lost >= 1:
            out.append((v, lost, _normalize_tz_phone(phones.get(v.id) or '') or None))
    return out


def _outage_template(reyee, sw):
    """A humble apology: what happened, what we give back, where to see the time left ({link})."""
    if reyee:
        return ('Ndugu mteja, tunaomba radhi kwa kukatika kwa intaneti kulikotokana na hitilafu ya kiufundi. Kama fidia, '
                'tumekupa vocha ya bure ya {time}: {code}. Angalia muda wako: {link}' if sw else
                'Dear customer, we sincerely apologise for the internet outage caused by a technical fault. To make up for it, '
                'here is a free {time} code: {code}. See your time left: {link}')
    return ('Ndugu mteja, tunaomba radhi kwa kukatika kwa intaneti kulikotokana na hitilafu ya kiufundi. Kama fidia, '
            'tumekuongezea {time} bure kwenye vocha yako {code}. Angalia muda wako: {link}' if sw else
            'Dear customer, we sincerely apologise for the internet outage caused by a technical fault. To make up for it, '
            "we've added {time} free to your code {code}. See your time left: {link}")


def _my_link(token):
    return f'{Config.PUBLIC_URL}/my/{token}'


def _phone_codes(tenant_id, phone, days=30):
    """A customer's codes at a business (bought by or for this phone, or given to it after an outage), newest first:
    [(voucher, payment or None, outage credits for it, credit that gave it or None)]."""
    since = datetime.utcnow() - timedelta(days=days)
    pays = Payment.query.filter(Payment.tenant_id == tenant_id, Payment.status == 'paid', Payment.voucher_id.isnot(None),
                                or_(Payment.phone == phone, Payment.gift_phone == phone), Payment.paid_at >= since).all()
    by_voucher = {p.voucher_id: p for p in pays if not (p.gift_phone and p.gift_phone != phone)}
    gifts = OutageCredit.query.join(Outage).filter(Outage.tenant_id == tenant_id, OutageCredit.phone == phone,
                                                   OutageCredit.gift_voucher_id.isnot(None), Outage.created_at >= since).all()
    given = {c.gift_voucher_id: c for c in gifts}
    ids = set(by_voucher) | set(given)
    vouchers = Voucher.query.filter(Voucher.id.in_(ids)).all() if ids else []
    credits = {}
    for c in OutageCredit.query.filter(OutageCredit.voucher_id.in_(ids)).all() if ids else []:
        credits.setdefault(c.voucher_id, []).append(c)
    out = [(v, by_voucher.get(v.id), credits.get(v.id, []), given.get(v.id)) for v in vouchers]
    order = {'active': 0, 'unused': 1, 'expired': 2, 'disabled': 3}
    return sorted(out, key=lambda x: (order.get(x[0].state, 9), -(x[0].id)))


@app.route('/vouchers/outage', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def outage():
    if request.method == 'POST':
        _check_csrf()
    f = request.form if request.method == 'POST' else request.args
    page = _outage_work(f, apply=request.method == 'POST' and f.get('action') == 'apply')
    if page.get('done'):
        flash(page['done'], 'success')
        return redirect(url_for('outage', site_id=page['site'].id))
    if page['problem']:
        flash(page['problem'], 'danger')
    return render_template('vouchers/outage.html', **page)


def _outage_work(f, apply=False):
    """The guests an outage hit and what they get; `apply`: give it to them (the web page and the mobile app).
    f: site_id, starts_at, ends_at (local time), give, text, sms, picking + vid (the codes ticked), note."""
    tenant = current_tenant()
    sites = tenant_sites()
    sw = getattr(current_user, 'language', None) == 'sw'
    site = next((x for x in sites if x.id == f.get('site_id', type=int)), None) or next((x for x in sites if x.ruijie_ready), sites[0])
    reyee = bool(site.ruijie_ready)
    offset = _local_offset()
    parse = lambda x: datetime.strptime(x, '%Y-%m-%dT%H:%M') - offset if x else None
    now = datetime.utcnow()
    items, problem = [], None
    try:
        starts, ends = parse(f.get('starts_at')), parse(f.get('ends_at'))
    except ValueError:
        starts = ends = None
        problem = tr('Check the dates.')
    lengths = sorted({int(p['minutes']) for p in _ruijie_info(site).get('packages', []) if p.get('minutes')}) if reyee else []
    give = f.get('give', type=int)                      # minutes for everyone; 0/None = the time each one lost
    template = (f.get('text') or '').strip() or _outage_template(reyee, sw)
    # SMS on until the owner unticks it (the box only exists once guests are listed)
    send_sms = sms_is_configured() and (f.get('sms') == '1' if f.get('picking') else True)
    if starts and ends:
        if ends <= starts:
            problem = tr('The outage must end after it starts.')
        elif ends > now + timedelta(minutes=5):
            problem = tr("The outage can't end in the future.")
        elif ends - starts > timedelta(days=OUTAGE_MAX_DAYS):
            problem = tr('An outage can be up to {n} days.', n=OUTAGE_MAX_DAYS)
        else:
            items = _outage_affected(tenant, site, starts, ends)
    if reyee and lengths and give not in lengths:
        need = max((lost for _, lost, _ in items), default=0)
        give = next((m for m in lengths if m >= need), lengths[-1])
    if not reyee and give not in (60, 120, 180, 360, 720, 1440, 2880):
        give = 0
    picked = {int(x) for x in f.getlist('vid') if x.isdigit()} if f.get('picking') else {v.id for v, _, _ in items}
    chosen = [(v, lost, phone) for v, lost, phone in items if v.id in picked]
    minutes_for = lambda lost: give or lost
    sms_lang = 'sw' if sw else 'en'
    texts = [(phone, f'{tenant.name}: ' + template.replace('{time}', portal_ui.duration(minutes_for(lost), sms_lang))) for v, lost, phone in chosen if phone]
    texts = [(p, t.replace('{link}', _my_link('abcdefg'))) for p, t in texts]
    parts = max((sms_parts(t.replace('{code}', 'X' * 8)) for _, t in texts), default=1)
    cost = Decimal(len(texts) * parts * Config.SMS_PRICE) if send_sms else Decimal(0)
    balance = tenant_balance(tenant.id)[0] if tenant.payment_mode == 'platform' else None
    if apply and problem is None:
        if not chosen:
            problem = tr('Tick at least one code.')
        elif reyee and not lengths:
            problem = tr('Ruijie Cloud has no voucher packages for this site yet. Press Read packages on Sites, then try again.')
        elif send_sms and texts and '{code}' not in template and reyee:
            problem = tr('Keep {code} in the message: it is the free code the guest types.')
        elif send_sms and len(template) > 400:
            problem = tr('The message can be up to {n} characters.', n=400)
        elif send_sms and balance is not None and cost > balance:
            problem = tr('Your SafeNet Pay balance ({cur} {balance}) is less than the cost ({cur} {cost}).', cur=tenant.currency or 'TZS',
                         balance=f'{balance:,.0f}', cost=f'{cost:,.0f}')
        else:
            record = Outage(tenant_id=tenant.id, site_id=site.id, starts_at=starts, ends_at=ends, created_by_id=current_user.id,
                            note=(f.get('note') or '').strip()[:120] or None)
            db.session.add(record)
            db.session.flush()
            links = {p: _my_link(t) for p, t in _sms_contacts(tenant.id, sorted({ph for _, _, ph in chosen if ph})).items()}
            targets = []
            for v, lost, phone in chosen:
                m = minutes_for(lost)
                credit = OutageCredit(outage_id=record.id, voucher_id=v.id, minutes=m, phone=phone)
                if reyee:          # Ruijie Cloud keeps the code's time: a free code for the time lost
                    gift = _create_vouchers(1, v.plan, m, None, f'Outage {(starts + offset).strftime("%d/%m %H:%M")}',
                                            tenant=tenant.id, max_devices=v.max_devices, site_id=site.id)[0]
                    db.session.flush()
                    credit.gift_voucher_id = gift.id
                    if phone:
                        targets.append((phone, f'{tenant.name}: ' + template.replace('{time}', portal_ui.duration(m, sms_lang))
                                        .replace('{link}', links[phone]), gift.id))
                else:              # SafeNet keeps the time: the code's end moves later (from now, if it ended meanwhile)
                    new_end = max(v.expires_at, now) + timedelta(minutes=m)
                    v.validity_minutes = math.ceil((new_end - v.first_used_at).total_seconds() / 60)
                    v.expires_at = new_end
                    if phone:
                        targets.append((phone, f'{tenant.name}: ' + template.replace('{time}', portal_ui.duration(m, sms_lang))
                                        .replace('{code}', v.code).replace('{link}', links[phone])))
                db.session.add(credit)
            if send_sms and targets:
                campaign = SmsCampaign(tenant_id=tenant.id, site_id=site.id, kind='outage', text=template[:640], recipients=len(targets),
                                       parts=parts, status='sending', created_by_id=current_user.id)
                db.session.add(campaign)
                db.session.flush()
                record.campaign_id = campaign.id
            db.session.commit()
            if reyee:
                _ruijie_push_soon()
            if send_sms and targets:
                threading.Thread(target=_send_offer_campaign, args=(record.campaign_id, targets), daemon=True).start()
            log.info('tenant %s: outage %s at site %s, %d codes made up for', tenant.id, record.id, site.id, len(chosen))
            done = (tr('{n} guests got a free code for the time they lost.', n=len(chosen)) if reyee else
                    tr('{n} codes got their lost time back.', n=len(chosen))) \
                + (' ' + tr('{n} SMS are being sent.', n=len(targets)) if send_sms and targets else '')
            return {'done': done, 'site': site}
    history = Outage.query.filter_by(tenant_id=tenant.id).order_by(Outage.id.desc()).limit(10).all()
    local = lambda d: (d + offset).strftime('%Y-%m-%dT%H:%M') if d else ''
    return dict(problem=problem, sites=sites, site=site, reyee=reyee, lengths=lengths, give=give,
                starts_local=local(starts), ends_local=local(ends) or local(now), items=items, picked=picked,
                chosen=len(chosen), with_phone=len(texts), template=template, send_sms=send_sms, sms_ready=sms_is_configured(),
                parts=parts, cost=cost, balance=balance, currency=tenant.currency or 'TZS', price=Config.SMS_PRICE,
                history=history, offset=offset, checked=bool(starts and ends and problem is None),
                first=_outage_first(tenant, chosen, give, reyee, sms_lang))


def _outage_first(tenant, chosen, give, reyee, lang):
    """The first ticked guest with a phone, for the SMS preview: their phone, code, time given and their own link."""
    v, lost, phone = next(((v, lost, ph) for v, lost, ph in chosen if ph), (None, 0, None))
    if v is None:
        return None
    contact = SmsContact.query.filter_by(tenant_id=tenant.id, phone=phone).first()
    return {'phone': '0' + phone[3:] if phone.startswith('255') else phone, 'code': '48213907' if reyee else v.code,
            'own_code': v.code, 'lost': format_minutes(lost), 'time': portal_ui.duration(give or lost, lang),
            'link': _my_link(contact.token if contact else 'k7m2xq9'), 'prefix': f'{tenant.name}: '}


@app.route('/my/<token>')
def my_codes(token):
    """A customer's own page from an SMS link: each code's time left, the offer it was bought with, and what was
    given back after an outage (only this phone's codes at this business)."""
    contact = SmsContact.query.filter_by(token=(token or '')[:12].lower()).first_or_404()
    rows = []
    offset = _local_offset()
    for v, pay, credits, given in _phone_codes(contact.tenant_id, contact.phone):
        rows.append({'code': v.code, 'state': v.state, 'left': v.remaining_label, 'package': (pay.package_name if pay else None),
                     'validity': format_minutes(v.validity_minutes), 'offer': pay.offer_name if pay else None,
                     'ends': (v.expires_at + offset).strftime('%d/%m %H:%M') if v.expires_at else None,
                     'added': [c.minutes for c in credits if not c.gift_voucher_id],
                     'gift': ({'minutes': given.minutes, 'when': (given.outage.starts_at + offset).strftime('%d/%m')} if given else None),
                     'gave': [c.gift.code for c in credits if c.gift is not None]})
    return render_template('offers/my.html', business=contact.tenant.name, rows=rows, token=contact.token,
                           fmt=format_minutes, support=contact.tenant.phone or '')


@app.route('/stop/<token>', methods=['GET', 'POST'])
def stop_offers(token):
    """A customer's stop link from an offer SMS: no more offers from that business (or start again)."""
    contact = SmsContact.query.filter_by(token=(token or '')[:12].lower()).first_or_404()
    if request.method == 'POST':
        _check_csrf()
        contact.stopped_at = None if request.form.get('action') == 'start' else datetime.utcnow()
        db.session.commit()
        return redirect(url_for('stop_offers', token=contact.token))
    return render_template('offers/stop.html', contact=contact, business=contact.tenant.name)


# Payments
log = logging.getLogger('safenet')


def platform_provider():
    """Provider SafeNet Pay uses now (the platform admin switches it in Platform: Billing)."""
    row = db.session.get(PlatformSetting, 'payment_provider')
    if row and row.value in paylib.PROVIDERS:
        return row.value
    # Default: Snippe (PAYMENT_PROVIDER); until its key is set, the other provider if that one is ready
    wanted = Config.PAYMENT_PROVIDER if Config.PAYMENT_PROVIDER in paylib.PROVIDERS else 'snippe'
    other = 'clickpesa' if wanted == 'snippe' else 'snippe'
    if not paylib.is_ready(paylib.platform_account(wanted, _platform_snippe_creds() if wanted == 'snippe' else None)) and \
            paylib.is_ready(paylib.platform_account(other, _platform_snippe_creds() if other == 'snippe' else None)):
        return other
    return wanted


def _setting_secret(key):
    row = db.session.get(PlatformSetting, key)
    return secretbox.decrypt(row.value) if row and row.value else ''


def _platform_snippe_creds():
    """SafeNet's Snippe keys: saved in Platform: Billing (encrypted), else from .env."""
    return snippe.Credentials(_setting_secret('snippe_api_key') or Config.SNIPPE_API_KEY,
                              _setting_secret('snippe_webhook_key') or Config.SNIPPE_WEBHOOK_KEY)


def _platform_account(provider=None):
    provider = provider or platform_provider()
    return paylib.platform_account(provider, _platform_snippe_creds() if provider == 'snippe' else None)


def _own_account(tenant):
    if tenant.own_provider == 'snippe':
        return paylib.Account('snippe', snippe.Credentials(secretbox.decrypt(tenant.snippe_api_key_enc),
                                                             secretbox.decrypt(tenant.snippe_webhook_key_enc)), 'own')
    return paylib.Account('clickpesa', clickpesa.Credentials(tenant.clickpesa_client_id or '',
                                                               secretbox.decrypt(tenant.clickpesa_api_key_enc),
                                                               secretbox.decrypt(tenant.clickpesa_checksum_key_enc)), 'own')


def _tenant_account(tenant):
    """Account that receives this tenant's package sales: their own, or SafeNet Pay."""
    return _own_account(tenant) if tenant.payment_mode == 'own' else _platform_account()


def _payment_account(payment):
    """The account a payment was made with (not today's setting: the admin may have switched since)."""
    if payment.provider_account == 'own':
        return _own_account(payment.tenant)
    return _platform_account(payment.provider or 'clickpesa')


def payment_networks(tenant=None):
    return paylib.networks(_tenant_account(tenant) if tenant is not None else _platform_account())


def _a(name):
    """'an Airtel Money', 'a M-Pesa' (as it is read: 'em-pesa' still takes 'a' in everyday use)."""
    return f"{'an' if name[:1].upper() in 'AEIOU' else 'a'} {name}"


def check_network(phone, network_id, amount, currency='TZS', networks=None):
    """Error message if this number/network/amount can't be paid, else None."""
    networks = payment_networks() if networks is None else networks
    if not networks:
        return None
    by_id = {n['id']: n for n in networks}
    known = portal_ui.network_for_phone(phone)
    if network_id is None:                      # no choice made (e.g. Billing): judge by the number
        network_id = known
        if network_id and network_id not in by_id:
            return (f"{portal_ui.NETWORKS[network_id]['name']} numbers can't pay yet. "
                    f"Use {', '.join(n['name'] for n in networks)}.")
        if network_id is None:
            return None
    net = by_id.get(network_id)
    if not net:
        return 'Choose your mobile-money network.'
    if known and known != network_id:
        other = portal_ui.NETWORKS[known]['name']
        if known in by_id:
            return f"That looks like {_a(other)} number. Choose {other}, or enter your {net['name']} number."
        return f"That is {_a(other)} number, and {other} isn't available yet. Use {_a(net['name'])} number."
    if net['min_amount'] and amount < net['min_amount']:
        return (f"{net['name']} payments start from {currency} {net['min_amount']:,}. "
                f"Choose a bigger package or another network.")
    return None


def _normalize_tz_phone(raw):
    """0712 345 678 / +255 712 345 678 / 712345678 / +255 0712... -> 255712345678, else None (see portal_ui)."""
    return portal_ui.normalize_phone(raw)


def _fee_percent(tenant):
    return Decimal(str(tenant.fee_percent if tenant.fee_percent is not None else Config.PLATFORM_FEE_PERCENT))


def sms_parts(text):
    """How many SMS a message is billed as: 160 plain characters (153 each when split), 70 with other characters."""
    gsm = all(ord(ch) < 128 for ch in text)
    single, part = (160, 153) if gsm else (70, 67)
    return 1 if len(text) <= single else -(-len(text) // part)


def _sms_on(tenant):
    """Voucher codes go to paying guests by SMS (the tenant pays per SMS)."""
    return bool(tenant is not None and tenant.sms_to_guests and sms_is_configured())


def _guest_sms(payment, to, text, kind):
    """Send an SMS to a tenant's guest and charge the tenant for it. Caller commits."""
    if not to or not _sms_on(payment.tenant):
        return
    parts = sms_parts(text)
    db.session.add(SmsCharge(tenant_id=payment.tenant_id, site_id=payment.site_id, payment_id=payment.id, phone=to, kind=kind,
                             parts=parts, amount=Decimal(parts * Config.SMS_PRICE),
                             method='balance' if payment.provider_account == 'platform' else 'bill'))
    send_sms_async(to, text, payment.reference)


def _owner(tenant):
    return Admin.query.filter_by(tenant_id=tenant.id, role='owner', is_active=True).order_by(Admin.id).first()


def _owner_phone(tenant):
    return _normalize_tz_phone(tenant.notify_phone or '') or _normalize_tz_phone(tenant.phone or '')


def _owner_sms(tenant, text, kind, payment=None):
    """SMS to the business owner (sale alert, daily summary), charged like guest SMS. Caller commits."""
    to = _owner_phone(tenant)
    if not to or not sms_is_configured():
        return False
    parts = sms_parts(text)
    db.session.add(SmsCharge(tenant_id=tenant.id, site_id=payment.site_id if payment else None,
                             payment_id=payment.id if payment else None, phone=to, kind=kind, parts=parts,
                             amount=Decimal(parts * Config.SMS_PRICE),
                             method='balance' if tenant.payment_mode == 'platform' else 'bill'))
    send_sms_async(to, text, payment.reference if payment else None)
    return True


def _masked(phone):
    """0684***111 (enough for the owner to recognise a regular, not a full number in an SMS)."""
    local = '0' + phone[3:] if phone and phone.startswith('255') else (phone or '')
    return local[:4] + '***' + local[-3:] if len(local) >= 8 else local


def _day_stats(tenant, day_start=None):
    """Today's figures for a business (local day): sales, guests, data."""
    start = day_start or _local_midnight_utc()
    tid = tenant.id
    view = _site_filters(tid, None)
    paid = Payment.query.filter(Payment.tenant_id == tid, Payment.status == 'paid', Payment.paid_at >= start)
    online = Decimal(str(paid.with_entities(func.coalesce(func.sum(Payment.amount), 0)).scalar()))
    cash = Decimal(str(Voucher.query.filter(Voucher.tenant_id == tid, Voucher.first_used_at >= start,
                                            Voucher.batch != 'online-payments')
                       .with_entities(func.coalesce(func.sum(Voucher.price), 0)).scalar()))
    sessions = view['sessions'](RadAcct.query).filter(or_(RadAcct.acctstarttime >= start, RadAcct.acctstoptime.is_(None),
                                                          RadAcct.acctstoptime >= start))
    guests = sessions.with_entities(func.count(func.distinct(RadAcct.callingstationid))).scalar() or 0
    data = sessions.with_entities(func.coalesce(func.sum(RadAcct.acctinputoctets), 0) + func.coalesce(func.sum(RadAcct.acctoutputoctets), 0)).scalar() or 0
    return {'online': online, 'cash': cash, 'total': online + cash, 'sales': paid.count(), 'guests': int(guests), 'bytes': int(data)}


def _gb(n):
    return f'{n / 1e9:.1f} GB' if n >= 1e8 else f'{n / 1e6:.0f} MB'


# ---------------------------------------------------------------- app notifications (push + the app's alerts list)
PUSH_KINDS = ('sale', 'failed', 'daily', 'device', 'withdrawal', 'billing', 'news', 'platform')
PUSH_KIND_NAMES = {
    'sale': ('New sales', 'Each payment a guest makes'),
    'failed': ('Payment problems', "A guest's payment fails, comes in short, or is paid but gets no code"),
    'daily': ("Today's summary", 'Sales, guests and data at 9 pm'),
    'device': ('Devices offline', 'A gateway, router or access points stops answering, and when it is back'),
    'withdrawal': ('Withdrawals', 'When your money is sent, or a withdrawal is not approved'),
    'billing': ('SafeNet plan', 'Renewals, and reminders before your plan ends'),
    'news': ('News from SafeNet', 'Announcements and important notices'),
    'platform': ('Platform: to handle', 'Withdrawals to pay and deletion requests (platform team)'),
}


def _push_allowed(admin, kind):
    """Whether this person's role gets this kind of alert at all."""
    if kind == 'platform':
        return admin.is_superadmin
    if kind in ('sale', 'failed'):
        return admin.has_role('admin') or admin.is_viewer
    if kind == 'daily':
        return admin.has_role('admin') or (admin.is_viewer and not admin.site_id)
    if kind == 'withdrawal':
        return admin.has_role('owner')
    if kind == 'billing':
        return admin.has_role('admin')
    return kind in PUSH_KINDS


def _push_wants(admin, kind, site_id=None):
    if not admin.is_active or not _push_allowed(admin, kind) or kind in (admin.push_off or '').split(','):
        return False
    return not (site_id and admin.site_id and not admin.is_superadmin and admin.site_id != site_id)   # partner of one site


def notify(tenant_id, kind, texts, link=None, site_id=None, people=None):
    """Alert the people of a business who get this kind of alert (or `people`): a row in each one's alerts list in the
    app, and a push notification to their phones. texts: (title, body), or {'en': (title, body), 'sw': (title, body)}.
    Caller commits. Never raises: an alert must not break what triggered it."""
    try:
        if people is None:
            people = Admin.query.filter_by(tenant_id=tenant_id, is_active=True).all() if tenant_id else []
        sends = []
        for admin in people:
            if not _push_wants(admin, kind, site_id):
                continue
            title, body = (texts.get(admin.language) or texts['en']) if isinstance(texts, dict) else texts
            db.session.add(Notification(admin_id=admin.id, tenant_id=tenant_id or admin.tenant_id, kind=kind, title=title[:140],
                                        body=(body or '')[:500], link=link))
            sends.append((admin.id, title, body or ''))
        if sends and push.can_send():
            _push_async(sends, {'kind': kind, 'link': link or ''})
        return len(sends)
    except Exception:
        log.exception('notification %s for tenant %s failed', kind, tenant_id)
        return 0


def _push_deliver(sends, data):
    """Send to every phone of each person; forget phones Firebase says are gone."""
    with app.app_context():
        try:
            for admin_id, title, body in sends:
                for device in PushDevice.query.filter_by(admin_id=admin_id).all():
                    if push.send(device.token, title, body, data) == 'gone':
                        db.session.delete(device)
            db.session.commit()
        except Exception:
            db.session.rollback()
            log.exception('push delivery failed')


def _push_async(sends, data):
    threading.Thread(target=_push_deliver, args=(sends, data), daemon=True).start()


def _superadmins():
    return Admin.query.filter_by(is_superadmin=True, is_active=True).all()


def _payment_detail(payment):
    """'1 Day, Shop' (the site only when the business has more than one)."""
    site = db.session.get(Site, payment.site_id) if payment.site_id else None
    where = site.name if site and Site.query.filter_by(tenant_id=payment.tenant_id).count() > 1 else ''
    return ', '.join(x for x in (payment.package_name, where) if x)


PAYMENT_RETRIED = ('unreachable', 'timed out')      # failed only for want of an answer: checked again, so no alert yet


def _payment_problem(payment, problem, note=None):
    """A guest's payment went wrong: problem 'failed' (not completed), 'review' (less money came than the price; no
    code given) or 'no_code' (paid, but Ruijie Cloud couldn't make the code). Once per payment. Caller commits."""
    try:
        if not payment.tenant_id:
            return
        reason = (note or payment.message or '').strip().rstrip('.')
        if problem == 'failed' and payment.provider_status != 'FAILED' and any(w in reason.lower() for w in PAYMENT_RETRIED):
            return
        if problem == 'failed' and payment.created_at and payment.created_at < datetime.utcnow() - timedelta(days=1):
            return                  # settled days later by the sync: no news to anyone, it's on the Payments page
        ref = payment.reference
        if Notification.query.filter(Notification.tenant_id == payment.tenant_id, Notification.kind == 'failed',
                                     Notification.created_at >= payment.created_at - timedelta(minutes=1),
                                     Notification.body.like(f'%{ref}%')).first():
            return
        money = f'{payment.currency} {payment.amount:,.0f}'
        who = ', '.join(x for x in (_payment_detail(payment), _masked(payment.phone)) if x)
        plain = reason if note or problem != 'failed' else _payment_reason_en(payment).rstrip('.')
        why = f' {plain[:200]}.' if plain else ''
        why_sw = f" {(i18n.SW.get(plain + '.') or plain)[:200].rstrip('.')}." if plain else ''
        texts = {
            'failed': {'en': (f'Payment failed: {money}', f'{who}.{why} Ref {ref}'),
                       'sw': (f'Malipo hayakukamilika: {money}', f'{who}.{why_sw} Kumb. {ref}')},
            'review': {'en': (f'Payment to check: {money}', f'{who} paid less than the price ({reason}). No code was given. Ref {ref}'),
                       'sw': (f'Malipo ya kuangalia: {money}', f'{who} amelipa pungufu ya bei ({reason}). Hakuna namba iliyotolewa. Kumb. {ref}')},
            'no_code': {'en': (f'Paid, but no code: {money}', f'{who}. Ruijie Cloud could not make the code ({reason}). '
                                                              f'Give the guest a code by hand. Ref {ref}'),
                        'sw': (f'Amelipa, hakuna namba: {money}', f'{who}. Ruijie Cloud imeshindwa kutengeneza namba ({reason}). '
                                                                  f'Mpe mteja namba kwa mkono. Kumb. {ref}')},
        }[problem]
        notify(payment.tenant_id, 'failed', texts, link='payments', site_id=payment.site_id)
    except Exception:
        log.exception('payment problem alert %s failed', payment.reference)


def _sale_alert(payment):
    """A guest paid: a push to the business's phones, and the 'New sale' SMS to the owner if they asked for it. Caller commits."""
    tenant = payment.tenant
    if not tenant:
        return
    detail = _payment_detail(payment)
    total = _day_stats(tenant)['total']
    money = f'{payment.currency} {payment.amount:,.0f}'
    notify(tenant.id, 'sale', {'en': (f'New sale: {money}', f'{detail} · {_masked(payment.phone)}. Today: {payment.currency} {total:,.0f}'),
                               'sw': (f'Mauzo mapya: {money}', f'{detail} · {_masked(payment.phone)}. Leo jumla: {payment.currency} {total:,.0f}')},
           link='payments', site_id=payment.site_id)
    if not tenant.notify_sale_sms:
        return
    owner = _owner(tenant)
    sw = owner is not None and owner.language == 'sw'
    text = (f'SafeNet: Mauzo {payment.currency} {payment.amount:,.0f} ({detail}) {_masked(payment.phone)}. Leo jumla: {payment.currency} {total:,.0f}.'
            if sw else
            f'SafeNet: Sale {payment.currency} {payment.amount:,.0f} ({detail}) from {_masked(payment.phone)}. Today: {payment.currency} {total:,.0f}.')
    _owner_sms(tenant, text, 'sale', payment)


def _daily_summary_text(tenant, stats, sw):
    cur = tenant.currency or 'TZS'
    day = datetime.now().strftime('%d/%m')
    balance = tenant_balance(tenant.id)[0] if tenant.payment_mode == 'platform' else None
    if sw:
        text = (f'SafeNet {day}: Mauzo {cur} {stats["total"]:,.0f} (mtandaoni {stats["online"]:,.0f}, vocha {stats["cash"]:,.0f}), '
                f'wateja {stats["guests"]}, data {_gb(stats["bytes"])}.')
        return text + (f' Salio: {cur} {balance:,.0f}.' if balance is not None else '')
    text = (f'SafeNet {day}: Sales {cur} {stats["total"]:,.0f} (online {stats["online"]:,.0f}, vouchers {stats["cash"]:,.0f}), '
            f'{stats["guests"]} guests, {_gb(stats["bytes"])} used.')
    return text + (f' Balance: {cur} {balance:,.0f}.' if balance is not None else '')


SUMMARY_HOUR = 21          # local time the daily summary goes out


def _send_daily_summaries(now_local=None):
    """At SUMMARY_HOUR, send each business that asked for it today's summary, once (claimed per tenant)."""
    now_local = now_local or datetime.now()
    if now_local.hour < SUMMARY_HOUR:
        return 0
    today = now_local.date()
    sent = 0
    in_app = db.session.query(Admin.tenant_id).join(PushDevice, PushDevice.admin_id == Admin.id)
    wanted = Tenant.query.filter(or_(Tenant.notify_daily_sms.is_(True), Tenant.notify_daily_email.is_(True), Tenant.id.in_(in_app)),
                                 Tenant.status != 'suspended',
                                 or_(Tenant.summary_sent_on.is_(None), Tenant.summary_sent_on < today)).all()
    for tenant in wanted:
        claimed = Tenant.query.filter(Tenant.id == tenant.id, or_(Tenant.summary_sent_on.is_(None), Tenant.summary_sent_on < today)) \
            .update({'summary_sent_on': today}, synchronize_session=False)
        db.session.commit()
        if not claimed:
            continue
        try:
            owner = _owner(tenant)
            sw = owner is not None and owner.language == 'sw'
            stats = _day_stats(tenant)
            text = _daily_summary_text(tenant, stats, sw)
            notify(tenant.id, 'daily', {'en': ("Today's summary", _daily_summary_text(tenant, stats, False).split(': ', 1)[-1]),
                                        'sw': ('Muhtasari wa leo', _daily_summary_text(tenant, stats, True).split(': ', 1)[-1])},
                   link='dashboard')
            if tenant.notify_daily_sms:
                _owner_sms(tenant, text, 'daily')
            if tenant.notify_daily_email and owner and owner.email:
                send_mail(owner.email, ('Muhtasari wa leo' if sw else "Today's summary") + f' - {tenant.name}',
                          text + '\n\n' + _link('dashboard') + '\n')
            db.session.commit()
            sent += 1
        except Exception:
            db.session.rollback()
            log.exception('daily summary for tenant %s failed', tenant.id)
    return sent


def _daily_summary_loop():
    while True:
        time.sleep(300)
        try:
            with app.app_context():
                _apply_platform_settings()
                _send_daily_summaries()
        except Exception:
            log.exception('daily summaries failed')


DEVICE_DOWN_SECONDS = 900       # no contact this long: "offline" alert (the dashboard shows it offline too)
DEVICE_UP_SECONDS = 180
_STARTED = time.time()


def _device_alert(tenant_id, site_id, name, down):
    name, name_sw = name if isinstance(name, tuple) else (name, name)
    if down:
        texts = {'en': (f'{name} is offline', 'No contact for 15 minutes. Guests there may not be able to connect: check its power and internet.'),
                 'sw': (f'{name_sw} haipo mtandaoni', 'Haijawasiliana kwa dakika 15. Wateja huenda wasiweze kuunganishwa: angalia umeme na intaneti yake.')}
    else:
        texts = {'en': (f'{name} is back online', 'Guests can connect again.'),
                 'sw': (f'{name_sw} imerudi mtandaoni', 'Wateja wanaweza kuunganishwa tena.')}
    notify(tenant_id, 'device', texts, link='sites', site_id=site_id)


def check_devices(now=None):
    """Alert a business when a gateway, VPN router or its WiFiDog access points stop answering, and when they are back.
    Once each way (is_down remembers the alert). Returns how many alerts were sent."""
    now = now or datetime.utcnow()
    down_before, up_after = now - timedelta(seconds=DEVICE_DOWN_SECONDS), now - timedelta(seconds=DEVICE_UP_SECONDS)
    sent = 0
    kinds = ((Gateway, Gateway.last_seen_at, Gateway.is_down, lambda d: d.name),
             (Router, Router.last_handshake_at, Router.is_down, lambda d: d.name),
             (Site, Site.wifidog_seen_at, Site.wifidog_down, lambda d: (f'{d.name} access points', f'Access points za {d.name}')))
    for model, seen, flag, name in kinds:
        active = model.wifidog_enabled.is_(True) if model is Site else model.is_active.is_(True)
        base = model.query.join(Tenant, Tenant.id == model.tenant_id).filter(active, Tenant.status != 'suspended', seen.isnot(None))
        # every one silent at once (several of them): SafeNet's own side is down (e.g. the VPN watcher), not theirs
        if base.count() > 3 and not base.filter(seen >= down_before).count():
            continue
        for d in base.filter(flag.is_(False), seen < down_before).all():
            setattr(d, flag.key, True)
            _device_alert(d.tenant_id, d.id if model is Site else d.site_id, name(d), True)
            sent += 1
        for d in base.filter(flag.is_(True), seen >= up_after).all():
            setattr(d, flag.key, False)
            _device_alert(d.tenant_id, d.id if model is Site else d.site_id, name(d), False)
            sent += 1
        db.session.commit()
    return sent


def _alerts_loop():
    """Every 5 minutes, one worker at a time: device alerts, and old alerts cleared from the app's list."""
    while True:
        time.sleep(300)
        if time.time() - _STARTED < DEVICE_DOWN_SECONDS:          # just restarted: devices haven't checked in yet
            continue
        with app.app_context():
            try:
                if db.session.execute(text("SELECT GET_LOCK('safenet_alerts', 0)")).scalar():
                    try:
                        check_devices()
                        Notification.query.filter(Notification.created_at < datetime.utcnow() - timedelta(days=90)).delete(synchronize_session=False)
                        db.session.commit()
                    finally:
                        db.session.execute(text("SELECT RELEASE_LOCK('safenet_alerts')"))
            except Exception:
                db.session.rollback()
                log.exception('alerts check failed')


def _month_start():
    now = datetime.utcnow()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def sms_totals(tid, since=None):
    """(SMS count, amount) charged to a tenant, optionally since a date."""
    q = db.session.query(func.coalesce(func.sum(SmsCharge.parts), 0), func.coalesce(func.sum(SmsCharge.amount), 0)).filter(
        SmsCharge.tenant_id == tid, *([SmsCharge.created_at >= since] if since else []))
    count, amount = q.one()
    return int(count), Decimal(str(amount))


def tenant_balance(tid):
    """(balance, earned, withdrawn) of platform-collected sales for a tenant, with what it deposited. SMS sent to its
    guests while SafeNet collects for it are taken from the balance."""
    earned = db.session.query(func.coalesce(func.sum(Payment.net_amount), 0)).filter(
        Payment.tenant_id == tid, Payment.status == 'paid', Payment.provider_account == 'platform').scalar()
    withdrawn = db.session.query(func.coalesce(func.sum(Withdrawal.amount), 0)).filter(
        Withdrawal.tenant_id == tid, Withdrawal.status.in_(('requested', 'sending', 'paid'))).scalar()
    earned, withdrawn = Decimal(str(earned)), Decimal(str(withdrawn))
    sms = db.session.query(func.coalesce(func.sum(SmsCharge.amount), 0)).filter(
        SmsCharge.tenant_id == tid, SmsCharge.method == 'balance').scalar()
    deposited = db.session.query(func.coalesce(func.sum(WalletDeposit.amount), 0)).filter(
        WalletDeposit.tenant_id == tid, WalletDeposit.status == 'paid').scalar()
    return earned + Decimal(str(deposited)) - withdrawn - Decimal(str(sms)) - plan_from_balance(tid), earned, withdrawn


def unspent_deposits(tid):
    """What is left of a business's deposits: SMS and plan payments use deposits first, then sales. This part of the
    balance can't be withdrawn (SafeNet isn't a way to send money)."""
    events = [(d.paid_at or d.created_at, Decimal(str(d.amount))) for d in WalletDeposit.query.filter_by(tenant_id=tid, status='paid')]
    if not events:
        return Decimal(0)
    first = min(at for at, _ in events)
    spent = db.session.query(SmsCharge.created_at, SmsCharge.amount).filter(
        SmsCharge.tenant_id == tid, SmsCharge.method == 'balance', SmsCharge.created_at >= first).all()
    spent += db.session.query(SubscriptionPayment.created_at, SubscriptionPayment.balance_amount).filter(
        SubscriptionPayment.tenant_id == tid, SubscriptionPayment.balance_amount > 0, SubscriptionPayment.created_at >= first,
        SubscriptionPayment.status.in_(('pending', 'paid', 'review'))).all()
    events += [(at, -Decimal(str(amount))) for at, amount in spent]
    left = Decimal(0)
    for _, amount in sorted(events, key=lambda e: e[0]):
        left = max(left + amount, Decimal(0))
    return min(left, max(tenant_balance(tid)[0], Decimal(0)))


def withdrawable(tid):
    """The balance a business can withdraw: its sales, without deposits."""
    return tenant_balance(tid)[0] - unspent_deposits(tid)


def plan_from_balance(tid):
    """What the business paid (or is paying) for its SafeNet plan out of its balance."""
    return Decimal(str(db.session.query(func.coalesce(func.sum(SubscriptionPayment.balance_amount), 0)).filter(
        SubscriptionPayment.tenant_id == tid, SubscriptionPayment.status.in_(('pending', 'paid', 'review'))).scalar()))


def _real_payer_name(payment, name):
    """A payer's name from the provider, unless it's only what SafeNet sent as the customer (site and business names)."""
    name = re.sub(r'\s+', ' ', (name or '')).strip()[:80]
    if not name:
        return None
    site = db.session.get(Site, payment.site_id) if payment.site_id else None
    tenant = db.session.get(Tenant, payment.tenant_id) if payment.tenant_id else None
    words = lambda t: set(re.findall(r'[a-z0-9]+', (t or '').lower()))
    ours = words(f'{site.name if site else ""} {tenant.name if tenant else ""} wifi guest safenet plan')
    return None if words(name) <= ours else name          # every word is from the names SafeNet sent


def _name_customer(payment):
    """The payer's name from the provider onto the business's customer record (a name the owner typed is kept)."""
    if not payment.payer_name or payment.status != 'paid' or not payment.tenant_id:
        return
    phone = _normalize_tz_phone(payment.phone or '')
    contact = SmsContact.query.filter_by(tenant_id=payment.tenant_id, phone=phone).first() if phone else None
    if contact is not None and not contact.name:
        contact.name = payment.payer_name


def _note_customer(payment):
    """A paid purchase adds the payer to the business's customers (and the friend a code was bought for). Caller commits."""
    phone = _normalize_tz_phone(payment.phone or '')
    if not phone or not payment.tenant_id:
        return
    contact = SmsContact.query.filter_by(tenant_id=payment.tenant_id, phone=phone).first()
    if contact is None:
        _sms_contacts(payment.tenant_id, [phone])
        db.session.flush()
        contact = SmsContact.query.filter_by(tenant_id=payment.tenant_id, phone=phone).first()
    when = payment.paid_at or datetime.utcnow()
    contact.purchases = (contact.purchases or 0) + 1
    contact.spent = (contact.spent or 0) + (payment.amount or 0)
    contact.first_paid_at = min(contact.first_paid_at or when, when)
    if not contact.last_paid_at or when >= contact.last_paid_at:
        contact.last_paid_at, contact.last_site_id, contact.last_package = when, payment.site_id, payment.package_name
    if payment.payer_name and not contact.name:
        contact.name = payment.payer_name
    friend = _normalize_tz_phone(payment.gift_phone or '')
    if friend and friend != phone and not SmsContact.query.filter_by(tenant_id=payment.tenant_id, phone=friend).first():
        _sms_contacts(payment.tenant_id, [friend])


def _fulfil_payment(payment):
    """Paid: issue a voucher for the package (once)."""
    if payment.voucher_id:
        return
    voucher = _create_vouchers(1, payment.plan, payment.validity_minutes, payment.amount, 'online-payments',
                               tenant=payment.tenant_id, max_devices=payment.max_devices, site_id=payment.site_id)[0]
    db.session.flush()
    payment.voucher_id = voucher.id
    payment.status = 'paid'
    payment.paid_at = datetime.utcnow()
    log.info('payment %s paid: voucher %s', payment.reference, voucher.code)
    try:
        with db.session.no_autoflush:
            _note_customer(payment)
    except Exception:
        log.exception('adding the customer of payment %s failed', payment.reference)
    _sale_alert(payment)
    if voucher.ruijie_state:
        _ruijie_push_soon(delay=1)       # after this payment is committed
    if payment.client_mac and not payment.gift_phone:
        voucher.first_mac = _mac_key(payment.client_mac)     # waits for this phone (see _returning_code)
    if voucher.ruijie_state:
        return                       # the code may still change on Ruijie Cloud: the SMS goes once it's made there
    _payment_sms(payment, voucher)


def _payment_sms(payment, voucher):
    """The paid code (and receipt) by SMS, when the business sends SMS to guests."""
    if not _sms_on(payment.tenant):
        return                       # the guest sees the code on screen; no SMS, no charge
    brand = _hotspot_settings(payment.tenant)
    help_line = f' Help: {brand["support"]}' if brand['support'] else ''
    valid = format_minutes(payment.validity_minutes)
    # Kept short: each SMS costs the tenant, and over 160 characters one message counts as two
    if payment.gift_phone:
        _guest_sms(payment, payment.gift_phone, f'{brand["name"]}: 0{payment.phone[3:]} bought you {payment.package_name} WiFi. '
                                                f'Code {voucher.code}, valid {valid} from first login.' + help_line, 'gift')
        _guest_sms(payment, payment.phone, f'{brand["name"]}: {payment.currency} {payment.charged:,.0f} received. '
                                           f'Code {voucher.code} sent to 0{payment.gift_phone[3:]}.', 'receipt')
        return
    _guest_sms(payment, payment.phone, f'{brand["name"]}: {payment.currency} {payment.charged:,.0f} received. '
                                       f'WiFi code {voucher.code}, valid {valid} from first login. '
                                       f'Keep it to reconnect.' + help_line, 'voucher')


PAYMENT_UNKNOWN_MINUTES = 30     # a provider that still doesn't know a payment by then never got it


PAYMENT_WATCH_DAYS = 21          # Snippe can complete a payment days after showing it as cancelled
PAYMENT_CHECKS_A_ROUND = 20      # a minute, by one worker: Snippe allows 60 requests a minute, and new payments need most of them
# (age of the payment in minutes, seconds between checks): Snippe's webhook tells us at once anyway
PAYMENT_CHECK_EVERY = ((10, 50), (60, 5 * 60), (24 * 60, 30 * 60), (None, 4 * 3600))


def _check_gap(age):
    """How long to wait before asking the provider about a payment of this age (a timedelta) again."""
    return timedelta(seconds=next(gap for most, gap in PAYMENT_CHECK_EVERY if most is None or age < timedelta(minutes=most)))


def _due_references(model, now):
    """Unfinished payments or deposits whose next check is due, the newest first. Each is claimed as it is given, so
    only one of the web server's workers asks about it."""
    rows = db.session.query(model.id, model.reference, model.created_at, model.checked_at).filter(
        model.status == 'pending', model.created_at >= now - timedelta(days=PAYMENT_WATCH_DAYS)).order_by(model.id.desc()).all()
    given = 0
    for id_, ref, created, checked in rows:
        if checked is not None and checked > now - _check_gap(now - created):
            continue
        mine = model.query.filter(model.id == id_,          # by id alone: locking the status index too would deadlock
                                  model.checked_at.is_(None) if checked is None else model.checked_at == checked) \
            .update({'checked_at': now}, synchronize_session=False)
        db.session.commit()
        if mine:
            yield ref
            given += 1
            if given >= PAYMENT_CHECKS_A_ROUND:
                return


def _payments_sync_due():
    """Keep SafeNet in step with Snippe/ClickPesa: settle every unfinished payment (a guest who closed the page, a
    webhook that never came, one Snippe cancelled and completed later), and look again at ones marked failed only
    because the provider didn't answer or hadn't decided (it may have taken the money)."""
    now = datetime.utcnow()
    lost = Payment.query.filter(Payment.status == 'failed', or_(
        and_(Payment.created_at >= now - timedelta(days=2), or_(Payment.provider_status.is_(None), Payment.provider_status != 'FAILED'),
             or_(Payment.message.like('%unreachable%'), Payment.message.like('%timed out%'))),
        # given up on while Snippe had it as cancelled, undecided or waiting
        and_(Payment.created_at >= now - timedelta(days=PAYMENT_WATCH_DAYS), Payment.provider_id.isnot(None),
             Payment.provider_status.in_(('CANCELLED', 'AMBIGUOUS', 'PENDING')), Payment.message.like('%did not reach the mobile-money%')))).all()
    for p in lost:
        p.status, p.message, p.checked_at = 'pending', 'Checking again with the payment provider', None
        log.info('payment %s: checking again with %s (was failed without a final answer)', p.reference, p.provider)
    db.session.commit()
    for ref in _due_references(Payment, now):
        try:
            p = _refresh_payment(ref, force=True)
            if p is not None and p.status != 'pending':
                log.info('payment %s settled by the sync: %s', ref, p.status)
        except Exception:
            db.session.rollback()
            log.exception('payment sync %s failed', ref)
    for ref in _due_references(WalletDeposit, now):
        try:
            _refresh_deposit(ref, force=True)
        except Exception:
            db.session.rollback()
            log.exception('deposit sync %s failed', ref)


@contextmanager
def _only_worker(name):
    """True for one of the web server's workers at a time (a MariaDB named lock). The lock has its own connection: the
    session gives its connection back at every commit, so it can't hold one."""
    with db.engine.connect() as conn:
        got = bool(conn.execute(text('SELECT GET_LOCK(:n, 0)'), {'n': name}).scalar())
        try:
            yield got
        finally:
            if got:
                conn.execute(text('SELECT RELEASE_LOCK(:n)'), {'n': name})


def _payments_sync_loop():
    while True:
        time.sleep(60)
        try:
            with app.app_context(), _only_worker('safenet_payments') as mine:
                if mine:
                    _payments_sync_due()
                    _settle_unclear_payouts()
        except Exception:
            log.exception('payment sync failed')


def _refresh_payment(reference, force=False):
    """Checks a pending payment with its provider. Locks the row so a payment is
    fulfilled exactly once even if the webhook and the portal poll race."""
    payment = Payment.query.filter_by(reference=reference).with_for_update().populate_existing().first()
    if not payment:
        db.session.rollback()
        return None
    now = datetime.utcnow()
    # the guest's page asks every few seconds; Snippe also tells us by itself (webhook) and limits how often we may ask
    due = force or not payment.checked_at or (now - payment.checked_at).total_seconds() >= (8 if payment.provider == 'snippe' else 3)
    if payment.status == 'pending' and due:
        payment.checked_at = now
        try:
            result = paylib.check(_payment_account(payment), reference, payment.provider_id)
        except paylib.PaymentError as e:
            log.warning('%s query %s failed: %s', payment.provider, reference, e)
            result = {'state': None, 'no_answer': True}
        if result.get('provider_id') and not payment.provider_id:
            payment.provider_id = str(result['provider_id'])[:64]        # found by our reference after a lost answer
        # no answer (Snippe busy or down) says nothing about the payment: one it has given an id stays open
        unsure = result.get('no_answer') and (payment.provider_id or now - payment.created_at < timedelta(days=1))
        if result['state'] is None and not unsure and (now - payment.created_at).total_seconds() > PAYMENT_UNKNOWN_MINUTES * 60:
            payment.status = 'failed'                  # the provider never heard of it: the request didn't get through
            payment.provider_status = 'UNKNOWN'        # a final answer, so the sync doesn't open it again
            payment.message = 'The payment request did not reach the mobile-money network.'
            _payment_problem(payment, 'failed')
        if result['state']:
            payment.provider_status = result.get('provider_status') or payment.provider_status
            payment.channel = result.get('channel') or payment.channel
            payment.payer_name = _real_payer_name(payment, result.get('payer_name')) or payment.payer_name
            _name_customer(payment)
            payment.message = (result.get('message') or '')[:255] or None
            if result['state'] == 'paid':
                collected = result.get('amount')
                if collected is not None and collected < payment.charged:
                    payment.status = 'review'
                    payment.message = f'Collected {collected}, expected {payment.charged}'
                    _payment_problem(payment, 'review')
                else:
                    _fulfil_payment(payment)
            elif result['state'] == 'failed':
                payment.status = 'failed'
                _payment_problem(payment, 'failed')
    db.session.commit()
    return payment


def _payment_reason_en(p):
    """Why a payment isn't paid, in plain words for the business ('' when paid)."""
    if p.status == 'paid':
        return ''
    message, state = (p.message or '').strip(), (p.provider_status or '').upper()
    low = message.lower()
    if p.status == 'pending' or (p.status == 'failed' and p.provider_id and 'did not reach the mobile-money' in low):
        if state == 'CANCELLED':
            return ('The request expired before the mobile network confirmed it. If the money was taken from the customer, '
                      'it is settled here when Snippe completes it.')
        if state == 'AMBIGUOUS':
            return 'The mobile network has not said yet whether the money was taken. SafeNet keeps checking.'
    if p.status == 'pending':
        return 'Waiting for the customer to enter the PIN.'
    if low.startswith('429') or 'too many requests' in low:
        return 'The payment service was too busy, so the PIN request was not sent. No money was taken: ask the customer to try again.'
    if 'unsupported mobile carrier' in low:
        return "This number's network is not supported for mobile-money payments."
    if 'unreachable' in low or 'timed out' in low:
        return 'The payment service did not answer. Ask the customer to try again.'
    if not message or low.rstrip('.') in ('payment failed', 'snippe: failed', 'clickpesa: failed', 'failed'):
        return 'The mobile network refused the payment and gave no reason. Ask the customer to try again.'
    return re.sub(r'^\d{3}: ', '', message)


def _payment_reason(p):
    return tr(_payment_reason_en(p)) if p.status != 'paid' else ''


def _payment_totals(query):
    """{status: (how many, amount)} of the payments a query finds."""
    rows = query.with_entities(Payment.status, func.count(Payment.id), func.coalesce(func.sum(Payment.amount), 0)).group_by(Payment.status)
    return {status: (int(n), Decimal(str(amount))) for status, n, amount in rows}


@app.route('/payments')
@login_required
def payments():
    page = request.args.get('page', 1, type=int)
    status = request.args.get('status', '', type=str)
    search = request.args.get('search', '', type=str).strip()
    query = _site_filters(tenant_id(), current_site())['payments'](scoped(Payment))
    if status:
        query = query.filter(Payment.status == status)
    if search:
        digits = re.sub(r'\D', '', search).lstrip('0')
        conds = [Payment.phone.like(f'%{search}%'), Payment.gift_phone.like(f'%{search}%'), Payment.reference.like(f'%{search}%'),
                 Payment.voucher_id.in_(db.session.query(Voucher.id).filter(Voucher.tenant_id == tenant_id(), Voucher.code == search))]
        if len(digits) >= 6:              # 0754..., +255 754..., 255754...: phones are kept as 255...
            digits = digits[3:] if digits.startswith('255') and len(digits) > 9 else digits
            conds += [Payment.phone.like(f'%{digits}'), Payment.gift_phone.like(f'%{digits}')]
        query = query.filter(or_(*conds))
    pf = _day_period()
    query = query.filter(*_within(pf, _paid_or_made()))
    pagination = query.order_by(Payment.created_at.desc()).paginate(
        page=page, per_page=Config.ITEMS_PER_PAGE, error_out=False)
    found = _payment_totals(query) if pf['on'] or status or search else None

    today = _local_midnight_utc()                  # today and this month in the viewer's local time
    local_today = today + _local_offset()
    month = local_today.replace(day=1) - _local_offset()
    tid = tenant_id()
    in_site = _site_filters(tid, current_site())['payments']
    paid_total = lambda since=None: in_site(db.session.query(func.coalesce(func.sum(Payment.amount), 0)).filter(
        Payment.tenant_id == tid, Payment.status == 'paid', *( [Payment.paid_at >= since] if since else []))).scalar()
    stats = {
        'today': paid_total(today),
        'month': paid_total(month),
        'all_time': paid_total(),
        'paid_count': in_site(scoped(Payment).filter_by(status='paid')).count(),
        'pending': in_site(scoped(Payment).filter_by(status='pending')).count(),
    }
    return render_template('payments/list.html', pagination=pagination, stats=stats, status=status, pf=pf, found=found, reason=_payment_reason,
                           search=search, currency=current_tenant().currency,
                           clickpesa_ready=paylib.is_ready(_tenant_account(current_tenant())))


@app.route('/payments/<int:payment_id>/refresh', methods=['POST'])
@login_required
def refresh_payment(payment_id):
    _check_csrf()
    payment = owned_or_404(Payment, payment_id)
    payment = _refresh_payment(payment.reference, force=True)
    flash(tr('Payment {reference}: {status}.', reference=payment.reference, status=tr(payment.status)), 'info')
    return redirect(request.referrer or url_for('payments'))


# Captive-portal gateway API (JSON, authenticated with X-SafeNet-Key)
def tenant_blocked(tenant):
    """Suspended, or subscription/trial over (after grace): no service for its guests."""
    if tenant.status == 'suspended':
        return True
    until = getattr(tenant, 'service_until', None)
    return bool(until and until < datetime.utcnow())


def _hash_key(key):
    return hashlib.sha256(key.encode()).hexdigest()


def portal_api(fn):
    """Authenticates a gateway by its X-SafeNet-Key and sets g.api_tenant.
    The legacy shared PORTAL_API_KEY maps to the default tenant."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        key = request.headers.get('X-SafeNet-Key', '')
        tenant = gw = None
        if key:
            gw = Gateway.query.filter_by(key_hash=_hash_key(key)).first()
            if gw is None and Config.PORTAL_API_KEY and hmac.compare_digest(key.encode(), Config.PORTAL_API_KEY.encode()):
                # the older shared key: register the box as a gateway of the default business (its main site),
                # so it shows on the dashboard and can be renamed, moved to a site or switched off like any other
                default = migrations.default_tenant()
                try:
                    db.session.add(Gateway(tenant_id=default.id, name='SafeNet gateway', key_prefix=key[:8], key_hash=_hash_key(key)))
                    db.session.commit()
                    app.logger.info('gateway with the shared key registered for %s', default.name)
                except IntegrityError:          # another request registered it at the same moment
                    db.session.rollback()
                gw = Gateway.query.filter_by(key_hash=_hash_key(key)).first()
            if gw is not None and gw.is_active:
                tenant = gw.tenant
                now = datetime.utcnow()
                if not gw.last_seen_at or (now - gw.last_seen_at).total_seconds() > 60:
                    gw.last_seen_at, gw.last_ip = now, _client_ip()
                    db.session.commit()
            else:
                gw = None                     # unknown or switched off
        if tenant is None:
            return jsonify(error='unauthorized'), 401
        if tenant_blocked(tenant):
            return jsonify(error='This network is suspended.'), 403
        g.api_tenant = tenant
        g.api_gateway = gw
        if gw is not None and gw.site_id:
            _site_seen(gw.site_id)
        return fn(*args, **kwargs)
    return wrapper


def _api_site_id():
    """Site of the gateway calling the API (older shared keys: the tenant's main site)."""
    gw = getattr(g, 'api_gateway', None)
    if gw is not None and gw.site_id:
        return gw.site_id
    return tenant_sites(g.api_tenant.id)[0].id


def _site_packages(query, site_id=None):
    """Packages sold at a site: its own plus the all-sites ones (default: the calling gateway's site)."""
    return query.filter(or_(Package.site_id.is_(None), Package.site_id == (site_id or _api_site_id())))


def _payment_json(payment):
    data = {
        'reference': payment.reference,
        'status': payment.status,
        'package': payment.package_name,
        'amount': f'{payment.charged:.0f}',
        'currency': payment.currency,
        'phone': payment.phone,
        'gift_phone': payment.gift_phone or '',
        'validity_minutes': payment.validity_minutes,
        'message': payment.message or '',
    }
    if payment.status == 'paid' and payment.voucher:
        data['code'] = payment.voucher.code
    return data


@app.route('/api/portal/packages')
@portal_api
def api_portal_packages():
    return jsonify(packages=_guest_packages(g.api_tenant, _api_site_id()), payments_enabled=paylib.is_ready(_tenant_account(g.api_tenant)),
                   networks=payment_networks(g.api_tenant))


def _gift_phone_field():
    """Friend's number from a portal buy form, when "buy for a friend" is ticked."""
    if not request.form.get('gift'):
        return None
    return (request.form.get('gift_phone') or '').strip()[:20] or ''


def _customer_fee(account, price):
    """Snippe keeps a share of each payment: the guest pays it on top, so the business gets the full price
    (ClickPesa already charges its fee to the payer). Whole shillings, rounded up."""
    rate = Decimal(str(Config.SNIPPE_FEE_PERCENT))
    if account.provider != 'snippe' or rate <= 0:
        return Decimal(0)
    return Decimal(math.ceil(price * 100 / (100 - rate))) - price


def _start_purchase(tenant, site_id, package, phone, network=None, mac=None, ip=None, nas=None, gift_phone=None):
    """Create a payment and send the PIN prompt. Returns (payment or None, error, HTTP status).
    gift_phone: bought for a friend, whose number gets the code by SMS (the payer's device isn't let in)."""
    phone = _normalize_tz_phone(str(phone or ''))
    if not phone:
        return None, 'Enter a valid mobile number, e.g. 0712 345 678.', 400
    if gift_phone is not None and not _sms_on(tenant):
        return None, "Buying for a friend isn't available here.", 400
    if gift_phone is not None:          # '' = "for a friend" ticked without a number
        gift_phone = _normalize_tz_phone(str(gift_phone))
        if not gift_phone:
            return None, "Enter your friend's mobile number, e.g. 0712 345 678.", 400
        if gift_phone == phone:
            gift_phone = None
    account = _tenant_account(tenant)
    if not paylib.is_ready(account):
        return None, 'Mobile payments are not available right now.', 503
    offer = _offer_for(tenant.id, package, site_id)
    price, minutes = offer.terms(package) if offer else (package.price, package.validity_minutes)
    if not _ruijie_can_use(db.session.get(Site, site_id) if site_id else None, minutes):
        return None, "This package isn't ready on this Wi-Fi yet. Choose another one, or ask the Wi-Fi owner.", 503
    # Gateways send the network the guest picked; older ones don't, then the number decides
    problem = check_network(phone, network or None, price, package.currency, networks=paylib.networks(account))
    if problem:
        return None, problem, 400
    recent = Payment.query.filter(Payment.phone == phone, Payment.status == 'pending',
                                  Payment.created_at >= datetime.utcnow() - timedelta(seconds=90)).count()
    if recent:
        return None, 'A payment request was just sent to this number. Check your phone, or wait a minute.', 429

    payment = Payment(
        tenant_id=tenant.id,
        reference='SN' + secrets.token_hex(6).upper(),
        package_id=package.id, package_name=package.name, plan_id=package.plan_id,
        validity_minutes=minutes, max_devices=package.max_devices or 1, phone=phone, gift_phone=gift_phone,
        amount=price, currency=package.currency, offer_id=offer.id if offer else None, offer_name=offer.name if offer else None,
        provider=account.provider, provider_account=account.owner,
        fee_amount=(price * _fee_percent(tenant) / 100).quantize(Decimal('0.01')) if account.owner == 'platform' else Decimal(0),
        customer_fee=_customer_fee(account, price),
        nas_identifier=(nas or '')[:64] or None,
        site_id=site_id,
        client_mac=(mac or '')[:17] or None,
        client_ip=(ip or '')[:45] or None,
    )
    payment.net_amount = payment.amount - payment.fee_amount
    db.session.add(payment)
    db.session.commit()
    try:
        site = db.session.get(Site, site_id) if site_id else None
        tx = paylib.start(account, payment.charged, phone, payment.reference, network or None,
                          webhook_url=_link('snippe_webhook') if account.provider == 'snippe' else None,
                          payer=(site.name if site else 'WiFi', tenant.name))      # shown as the customer in Snippe
        payment.provider_id, payment.channel = tx['provider_id'], tx['channel']
        payment.provider_status = tx['provider_status']
    except paylib.PaymentError as e:
        if e.unsure:        # e.g. a timeout: the PIN prompt may well have gone out; it's checked again until known
            log.warning('%s payment %s: no clear answer (%s); checking again', paylib.name(account), payment.reference, e.detail)
            payment.message = 'Waiting for the payment provider'
            db.session.commit()
            return payment, None, 200
        log.warning('%s payment %s failed: %s', paylib.name(account), payment.reference, e.detail)
        payment.status, payment.message = 'failed', e.detail
        _payment_problem(payment, 'failed')
        db.session.commit()
        return payment, str(e), 502
    db.session.commit()
    return payment, None, 200


@app.route('/api/portal/purchase', methods=['POST'])
@portal_api
def api_portal_purchase():
    data = request.get_json(silent=True) or {}
    package = _site_packages(Package.query.filter_by(id=data.get('package_id'), tenant_id=g.api_tenant.id,
                                                     is_active=True, show_on_portal=True)).first()
    if not package:
        return jsonify(error='That package is no longer available.'), 404
    payment, error, status = _start_purchase(g.api_tenant, _api_site_id(), package, data.get('phone', ''),
                                             str(data.get('network') or '')[:16], str(data.get('mac', '')),
                                             str(data.get('ip', '')), str(data.get('nas', '')),
                                             gift_phone=None if data.get('gift_phone') is None else str(data['gift_phone'])[:20])
    if error:
        return jsonify({**(_payment_json(payment) if payment else {}), 'error': error}), status
    return jsonify(_payment_json(payment))


@app.route('/api/portal/purchase/<reference>')
@portal_api
def api_portal_purchase_status(reference):
    if not Payment.query.filter_by(reference=reference, tenant_id=g.api_tenant.id).first():
        return jsonify(error='not found'), 404
    payment = _refresh_payment(reference)
    if not payment:
        return jsonify(error='not found'), 404
    return jsonify(_payment_json(payment))


# Gateway API (phase 2): login and accounting over HTTPS instead of RADIUS, so a
# gateway works from any ISP and is identified by its key, not its IP address.
def _subscriber_speeds(user, plan):
    """(upload, download) like "5M"; a user's own limits override the plan's."""
    up = (user.upload_speed if user else None) or (plan.upload_speed if plan else None)
    down = (user.download_speed if user else None) or (plan.download_speed if plan else None)
    return up or None, down or None


def _log_auth(username, accepted):
    db.session.add(RadPostAuth(username=username[:64], pass_field='', authdate=datetime.utcnow(),
                               reply='Access-Accept' if accepted else 'Access-Reject'))


def _devices_in_use(username, mac):
    """Other devices with a live session on this code (updated in the last 10 minutes)."""
    me = (mac or '').upper().replace(':', '-')
    recent = datetime.utcnow() - timedelta(minutes=10)
    rows = db.session.query(RadAcct.callingstationid).filter(
        RadAcct.username == username, RadAcct.acctstoptime.is_(None),
        func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime) >= recent).distinct()
    return {m for (m,) in rows if m and m.upper() != me}


def _gateway_authenticate(tenant, username, password, mac=None, site=None):
    """Same rules FreeRADIUS applies. Returns (ok, message, info)."""
    now = datetime.utcnow()
    voucher = Voucher.query.filter_by(code=username).with_for_update().populate_existing().first()
    user = None if voucher else RadUser.query.filter_by(username=username).first()
    owner = voucher.tenant_id if voucher else (user.tenant_id if user else None)
    secret = RadCheck.query.filter_by(username=username, attribute='Cleartext-Password').first()
    if owner != tenant.id or not secret or not hmac.compare_digest(secret.value.encode(), password.encode()):
        return False, "That code isn't valid. Check it and try again.", None

    if voucher:
        if voucher.status == 'disabled' or (voucher.expires_at and voucher.expires_at <= now):
            return False, 'Voucher expired or disabled', None
        if not voucher.works_at(site):
            return False, "This code doesn't work at this Wi-Fi.", None
        if mac and len(_devices_in_use(username, mac)) >= (voucher.max_devices or 1):
            return False, 'This code is already being used on another device.', None
        device = _mac_key(mac)
        # printed free vouchers: one per phone (the "Try free" button checks its own rules when it makes the code)
        if voucher.is_free and voucher.batch != GUEST_TRIAL_BATCH and device and not voucher.first_used_at and Voucher.query.filter(
                Voucher.tenant_id == tenant.id, Voucher.is_free.is_(True), Voucher.first_mac == device,
                Voucher.id != voucher.id).first():
            return False, 'This phone has already had a free trial. Buy a package to keep browsing.', None
        if not voucher.first_used_at:
            voucher.first_mac = device
            voucher.first_used_at = now
            voucher.expires_at = now + timedelta(minutes=voucher.validity_minutes)
            voucher.status = 'active'
        remaining = int((voucher.expires_at - now).total_seconds())
        up, down = _subscriber_speeds(None, voucher.plan)
    else:
        if not user.is_active:
            return False, 'This account is disabled', None
        if user.expires_at and user.expires_at <= now:
            return False, 'This account has expired', None
        remaining = int((user.expires_at - now).total_seconds()) if user.expires_at else None
        up, down = _subscriber_speeds(user, user.plan)
    return True, '', {'session_timeout': max(60, remaining) if remaining is not None else None,
                      'upload': up, 'download': down}


@app.route('/api/gateway/config')
@portal_api
def api_gateway_config():
    t = g.api_tenant
    hotspot = _hotspot_settings(t)
    cfg = portal_config(t)
    return jsonify(tenant=t.slug, android_app=_android_apk_link(), play_store=Config.PLAY_STORE_URL or None, hotspot_name=hotspot['name'], support=hotspot['support'],
                   terms=hotspot['terms'], currency=hotspot['currency'], acct_interim_seconds=60,
                   block_tethering=t.block_tethering,
                   gateway=g.api_gateway.name if g.api_gateway else None,
                   trial=_guest_trial(t, _gateway_site()),
                   portal={k: cfg.get(k) for k in ('color', 'style', 'title', 'message', 'language',
                                                   'show_voucher', 'show_packages', 'package_layout', 'logo_version', 'sms')})


def _gateway_site():
    """The site of the calling gateway box (one without a site belongs to the main site)."""
    site = db.session.get(Site, g.api_gateway.site_id) if g.api_gateway and g.api_gateway.site_id else None
    return site if site is not None and site.tenant_id == g.api_tenant.id else tenant_sites(g.api_tenant.id)[0]


@app.route('/api/portal/trial', methods=['POST'])
@portal_api
def api_portal_trial():
    """The gateway box's "Try free" button: a free code for this phone, if the business's rules allow it."""
    data = request.get_json(silent=True) or {}
    mac = str(data.get('mac') or '')[:17]
    site = _gateway_site()
    problem = _guest_trial_problem(g.api_tenant, mac, site)
    if problem:
        return jsonify(error=problem), 403
    return jsonify(code=_guest_trial_code(g.api_tenant, site, mac), minutes=g.api_tenant.guest_trial_minutes)


@app.route('/api/gateway/logo')
@portal_api
def api_gateway_logo():
    return _logo_response(g.api_tenant)


@app.route('/api/gateway/auth', methods=['POST'])
@portal_api
def api_gateway_auth():
    data = request.get_json(silent=True) or {}
    username = str(data.get('username', '')).strip()[:64]
    password = str(data.get('password', ''))[:128]
    if not username:
        return jsonify(ok=False, message='Enter your voucher code.')
    ok, message, info = _gateway_authenticate(g.api_tenant, username, password, str(data.get('mac') or '')[:17], _gateway_site())
    _log_auth(username, ok)
    db.session.commit()
    return jsonify(ok=ok, message=message, **(info or {}))


@app.route('/api/gateway/returning', methods=['POST'])
@portal_api
def api_gateway_returning():
    """{"mac"} -> {"code"} of a voucher this phone paid for and can still use, so the gateway can
    let a returning guest straight back in. {} when there is none."""
    code = _returning_code(g.api_tenant.id, str((request.get_json(silent=True) or {}).get('mac') or '')[:17], _gateway_site())
    return jsonify(code=code) if code else jsonify({})


def _acct_nas_ip():
    ip = (request.remote_addr or '')
    return ip if len(ip) <= 15 else '0.0.0.0'


@app.route('/api/gateway/sessions/check', methods=['POST'])
@portal_api
def api_gateway_sessions_check():
    """{"usernames": [...]} of guests online at the gateway -> {"disconnect": [...]}:
    deleted, disabled or expired users/vouchers, suspended tenant, or kicked by an admin."""
    names = [str(n)[:64] for n in (request.get_json(silent=True) or {}).get('usernames') or []][:1000]
    tenant = g.api_tenant
    if not names:
        return jsonify(disconnect=[])
    if tenant_blocked(tenant):
        return jsonify(disconnect=names)
    now = datetime.utcnow()
    vouchers = {v.code: v for v in Voucher.query.filter(Voucher.tenant_id == tenant.id, Voucher.code.in_(names))}
    users = {u.username: u for u in RadUser.query.filter(RadUser.tenant_id == tenant.id, RadUser.username.in_(names))}
    kicks = SessionKick.query.filter(SessionKick.tenant_id == tenant.id, SessionKick.username.in_(names),
                                     SessionKick.consumed_at.is_(None)).all()
    kicked = {k.username for k in kicks}
    for k in kicks:
        k.consumed_at = now
    db.session.commit()
    out = []
    for n in names:
        v, u = vouchers.get(n), users.get(n)
        if n in kicked:
            out.append(n)
        elif v:
            if v.status == 'disabled' or (v.expires_at and v.expires_at <= now):
                out.append(n)
        elif u:
            if not u.is_active or (u.expires_at and u.expires_at <= now):
                out.append(n)
        else:
            out.append(n)          # deleted
    return jsonify(disconnect=out)


@app.route('/api/gateway/accounting', methods=['POST'])
@portal_api
def api_gateway_accounting():
    """Batch of session events: {"events": [{"type": "start|interim|stop", "session_id",
    "username", "mac", "ip", "input_octets", "output_octets", "session_time",
    "terminate_cause", "time"}]}. input = uploaded by the guest, output = downloaded."""
    events = (request.get_json(silent=True) or {}).get('events') or []
    owned = {n for (n,) in db.session.execute(tenant_usernames(g.api_tenant.id))}
    groups = dict(db.session.query(RadUserGroup.username, RadUserGroup.groupname).filter(
        RadUserGroup.username.in_({str(e.get('username', ''))[:64] for e in events[:500]})).all()) if events else {}
    where = (g.api_gateway.name if g.api_gateway else 'gateway')[:50]
    stored = 0
    for e in events[:500]:
        username = str(e.get('username', ''))[:64]
        sid = str(e.get('session_id', ''))[:64]
        kind = e.get('type')
        if username not in owned or not sid or kind not in ('start', 'interim', 'stop'):
            continue
        try:
            at = datetime.utcfromtimestamp(int(e.get('time') or time.time()))
        except (TypeError, ValueError, OverflowError):
            at = datetime.utcnow()
        uid = hashlib.md5(f'{g.api_tenant.id}:{where}:{sid}'.encode()).hexdigest()
        row = RadAcct.query.filter_by(acctuniqueid=uid).first()
        if row is None:
            seconds = int(e.get('session_time') or 0)
            row = RadAcct(acctsessionid=sid, acctuniqueid=uid, username=username, nasipaddress=_acct_nas_ip(),
                          groupname=groups.get(username, ''), acctterminatecause='',
                          calledstationid=where, callingstationid=str(e.get('mac', '')).upper().replace(':', '-')[:50],
                          framedipaddress=str(e.get('ip') or '')[:15], nasporttype='Wireless-802.11',
                          acctstarttime=at - timedelta(seconds=seconds) if kind != 'start' else at,
                          acctsessiontime=0, acctinputoctets=0, acctoutputoctets=0)
            db.session.add(row)
        if kind != 'start':
            row.acctupdatetime = at
            row.acctsessiontime = int(e.get('session_time') or 0)
            row.acctinputoctets = int(e.get('input_octets') or 0)
            row.acctoutputoctets = int(e.get('output_octets') or 0)
        else:
            row.acctupdatetime = at
        if kind == 'stop':
            row.acctstoptime = at
            row.acctterminatecause = str(e.get('terminate_cause') or 'User-Request')[:32]
        stored += 1
    db.session.commit()
    return jsonify(stored=stored)


@app.route('/api/clickpesa/webhook', methods=['POST'])
def clickpesa_webhook():
    """ClickPesa PAYMENT RECEIVED / PAYMENT FAILED. The payload is only a hint:
    the payment is re-checked with ClickPesa before anything is granted."""
    data = (request.get_json(silent=True) or {}).get('data') or {}
    reference = str(data.get('orderReference', ''))[:20]
    if reference and re.fullmatch(r'[A-Za-z0-9]+', reference):
        try:
            if reference.startswith('SB'):
                _refresh_subscription(reference, force=True)
            elif reference.startswith('DP'):
                _refresh_deposit(reference, force=True)
            elif reference.startswith('WD'):
                w = Withdrawal.query.filter_by(payout_ref=reference).with_for_update().populate_existing().first()
                if w:
                    _refresh_withdrawal(w)
                    db.session.commit()
            else:
                _refresh_payment(reference, force=True)
        except Exception:
            db.session.rollback()
            log.exception('webhook refresh %s failed', reference)
    return jsonify(received=True)


# Live activity (polled by templates/live.html)
LIVE_STALE_MINUTES = 15   # open sessions with no accounting update for this long are not "online"


def _local_midnight_utc():
    """Start of today in the viewer's timezone (else the server's), as naive UTC."""
    offset = _local_offset()
    now_local = datetime.utcnow() + offset
    return now_local.replace(hour=0, minute=0, second=0, microsecond=0) - offset


def _day_period():
    """The period asked for (?period=, with from/to as YYYY-MM-DD for 'custom'), in the viewer's local days: first and last
    day, the same as UTC [since, until), its title, and args to keep it in links. Nothing asked: all time."""
    def day(text):
        try:
            d = datetime.strptime(text or '', '%Y-%m-%d').date()
        except ValueError:
            return None
        return d if 2000 <= d.year <= 2100 else None
    names = [('all', tr('All time')), ('today', tr('Today')), ('yesterday', tr('Yesterday')), ('7d', tr('Last 7 days')),
             ('30d', tr('Last 30 days')), ('this_month', tr('This month')), ('last_month', tr('Last month')),
             ('this_year', tr('This year')), ('custom', tr('Choose dates'))]
    period = request.args.get('period', 'all')
    offset = _local_offset()
    today = (datetime.utcnow() + offset).date()
    month = today.replace(day=1)
    first = last = None
    if period == 'custom':
        first, last = day(request.args.get('from')), day(request.args.get('to'))
        if first and last and first > last:
            first, last = last, first
    else:
        first, last = {'today': (today, today), 'yesterday': (today - timedelta(days=1),) * 2, '7d': (today - timedelta(days=6), today),
                       '30d': (today - timedelta(days=29), today), 'this_month': (month, today),
                       'last_month': ((month - timedelta(days=1)).replace(day=1), month - timedelta(days=1)),
                       'this_year': (today.replace(month=1, day=1), today)}.get(period, (None, None))
    if not first and not last:
        period = 'all'
    utc = lambda d: datetime(d.year, d.month, d.day) - offset
    show = lambda d: d.strftime('%d/%m/%Y')
    title = dict(names)['all'] if period == 'all' else show(first or last) if first == last else \
        f"{show(first) if first else '…'} – {show(last) if last else '…'}"
    args = {} if period == 'all' else {'period': period}
    if period == 'custom':
        args.update({k: d.isoformat() for k, d in (('from', first), ('to', last)) if d})
    return dict(period=period, first=first, last=last, since=utc(first) if first else None,
                until=utc(last + timedelta(days=1)) if last else None, title=title, names=names, args=args, on=period != 'all')


def _within(pf, col):
    """Conditions keeping `col` (a UTC time) inside a _day_period."""
    return ([col >= pf['since']] if pf and pf['since'] else []) + ([col < pf['until']] if pf and pf['until'] else [])


def _paid_or_made():
    """When a payment counts: when it was paid, else when it was started."""
    return func.coalesce(Payment.paid_at, Payment.created_at)


def _earnings_in(tid, pf):
    """A business's money within a period (all its sites)."""
    total = lambda col, *conds: Decimal(str(db.session.query(func.coalesce(func.sum(col), 0)).filter(*conds).scalar()))
    paid = [Payment.tenant_id == tid, Payment.status == 'paid', *_within(pf, _paid_or_made())]
    platform = paid + [Payment.provider_account == 'platform']
    sms = [SmsCharge.tenant_id == tid, *_within(pf, SmsCharge.created_at)]
    count = lambda *conds: db.session.query(func.count(Payment.id)).filter(*conds).scalar()
    return {'gross': total(Payment.amount, *paid), 'count': count(*paid), 'fees': total(Payment.fee_amount, *platform),
            'earned': total(Payment.net_amount, *platform),
            'withdrawn': total(Withdrawal.amount, Withdrawal.tenant_id == tid, Withdrawal.status.in_(('requested', 'sending', 'paid')),
                               *_within(pf, Withdrawal.created_at)),
            'sms_count': int(total(SmsCharge.parts, *sms)), 'sms': total(SmsCharge.amount, *sms),
            'plan': total(SubscriptionPayment.balance_amount, SubscriptionPayment.tenant_id == tid,
                          SubscriptionPayment.status.in_(('pending', 'paid', 'review')), *_within(pf, SubscriptionPayment.created_at)),
            'deposits': total(WalletDeposit.amount, WalletDeposit.tenant_id == tid, WalletDeposit.status == 'paid',
                              *_within(pf, func.coalesce(WalletDeposit.paid_at, WalletDeposit.created_at))),
            'cash': total(Voucher.price, Voucher.tenant_id == tid, Voucher.first_used_at.isnot(None),
                          Voucher.batch != 'online-payments', *_within(pf, Voucher.first_used_at))}


def _iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ') if dt else None


@app.route('/live')
@login_required
def live():
    return render_template('live.html', currency=current_tenant().currency)


@app.route('/live/disconnect', methods=['POST'])
@login_required
def live_disconnect():
    _check_csrf()
    username = (request.form.get('username') or '')[:64]
    owned = {n for (n,) in db.session.execute(tenant_usernames())}
    if username not in owned:
        abort(404)
    sent = disconnect_subscriber(tenant_id(), username)
    db.session.commit()
    return jsonify(ok=True, routers=sent)


def _ruijie_block(site, cloud, mac, name=''):
    """Block a phone on every Wi-Fi network of the site's Ruijie project (it can't join until unblocked)."""
    tpl, nets = cloud.wifi(site.ruijie_group_id)
    lists = cloud.blocked(site.ruijie_group_id)
    label = re.sub(r'[^\w\-@# ]', '', name)[:60] or 'SafeNet'
    for net in nets:
        entry = lists.setdefault(int(net['wlanId']), {'type': 'deny', 'macs': []})
        if entry['type'] != 'deny':
            raise ruijie.RuijieError(tr('Wi-Fi {name} lets in listed phones only, so it has no block list.', name=net.get('ssidName')))
        if not any(_mac_norm(m.get('mac')) == mac for m in entry['macs']):
            entry['macs'].append({'mac': mac, 'name': label})
    cloud.save_blocked(site.ruijie_group_id, tpl, lists)
    log.info('ruijie cloud: site %s blocked %s', site.id, mac)


def _ruijie_unblock(site, cloud, mac):
    tpl, _ = cloud.wifi(site.ruijie_group_id)
    lists = cloud.blocked(site.ruijie_group_id)
    for entry in lists.values():
        entry['macs'] = [m for m in entry['macs'] if _mac_norm(m.get('mac')) != mac]
    cloud.save_blocked(site.ruijie_group_id, tpl, lists)


RUIJIE_AP_CHECK_SECONDS = 600     # access points: read at most this often (each read is a Ruijie request)


def _ruijie_ap_watch(site, cloud, now=None):
    """Read the project's access points now and then, keep them for the control page, and alert the business when one
    goes offline or comes back (not on the first read: nothing to compare with)."""
    now = now or datetime.utcnow()
    if site.ruijie_aps_at and (now - site.ruijie_aps_at).total_seconds() < RUIJIE_AP_CHECK_SECONDS:
        return
    try:
        aps = cloud.device_list(site.ruijie_group_id)
    except ruijie.RuijieError as e:
        if ruijie.busy(str(e)):
            raise
        log.warning('ruijie cloud: reading access points of site %s failed: %s', site.id, e)
        return
    before = {a['sn']: a['online'] for a in json.loads(site.ruijie_aps or '[]')} if site.ruijie_aps_at else {}
    site.ruijie_aps, site.ruijie_aps_at = json.dumps(aps), now
    for ap in aps:
        was = before.get(ap['sn'])
        if was is None or was == ap['online']:
            continue
        name = ap['name'] or ap['sn']
        if ap['online']:
            texts = {'en': (f'{name} is back online', f'The access point at {site.name} answers again.'),
                     'sw': (f'{name} imerudi mtandaoni', f'Access point ya {site.name} inajibu tena.')}
        else:
            texts = {'en': (f'{name} is offline', f'The access point at {site.name} stopped answering Ruijie Cloud. Check its power and internet.'),
                     'sw': (f'{name} haipo mtandaoni', f'Access point ya {site.name} imeacha kujibu Ruijie Cloud. Angalia umeme na intaneti yake.')}
        notify(site.tenant_id, 'device', texts, link='sites', site_id=site.id)


def _reyee_site_or_404(site_id):
    site = owned_or_404(Site, site_id)
    if not site.ruijie_ready or (current_user.site_id and not current_user.is_superadmin and current_user.site_id != site.id):
        abort(404)
    return site


def _reyee_read(site):
    """What Ruijie Cloud has for the site, read now (the web page and the app): (data, guests logged in, error)."""
    data, error = {}, None
    try:
        with ruijie.lane('page'):
            cloud = _ruijie_cloud(site)
            g = site.ruijie_group_id
            data['aps'] = cloud.device_list(g)
            data['template'], data['wifi'] = cloud.wifi(g)
            blocked = cloud.blocked(g)
            data['blocked'] = sorted({_mac_norm(m.get('mac')): m.get('name') or '' for e in blocked.values() if e['type'] == 'deny'
                                      for m in e['macs'] if _mac_norm(m.get('mac'))}.items())
            data['portals'] = cloud.portals(g)
            logins = [x for x in cloud.logins(g) if str(x.get('onlineStatus')) == '1']
    except ruijie.RuijieError as e:
        error, logins = str(e), []
    site.ruijie_aps, site.ruijie_aps_at = (json.dumps(data['aps']), datetime.utcnow()) if 'aps' in data else (site.ruijie_aps, site.ruijie_aps_at)
    db.session.commit()
    codes = {v.code: v for v in Voucher.query.filter(Voucher.tenant_id == site.tenant_id,
                                                     Voucher.code.in_([str(x.get('account')) for x in logins] or ['-']))}
    phones = {_mac_norm(p.get('mac')): p for p in json.loads(site.ruijie_clients or '[]')}
    guests = []
    for x in logins:
        mac = _mac_norm(x.get('userMac'))
        v = codes.get(str(x.get('account') or ''))
        free = str(x.get('authType')) != RUIJIE_VOUCHER_LOGIN
        guests.append({'mac': mac, 'ip': x.get('userIp') or '', 'code': v.code if v else ('' if free else str(x.get('account') or '')),
                       'state': v.state if v else '', 'free': free and v is None, 'since': _ms_utc(x.get('loginTimes')),
                       'signal': (phones.get(mac) or {}).get('rssi')})
    return data, guests, error


@app.route('/sites/<int:site_id>/reyee')
@login_required
@role_required('admin')
def site_reyee(site_id):
    """Run the site's Reyee access points from SafeNet."""
    site = _reyee_site_or_404(site_id)
    tenant = db.session.get(Tenant, site.tenant_id)
    data, guests, error = _reyee_read(site)
    return render_template('sites_reyee.html', site=site, data=data, error=error, guests=guests,
                           trial=_guest_trial(tenant, site), auth_names=RUIJIE_AUTH_NAMES, ms=_ms_utc)


RUIJIE_AUTH_NAMES = {'15': 'Voucher', '8': 'One-Click (free)', '2': 'Account', '4': 'SMS', '19': 'Social login'}


def _reyee_do(site, form):
    """One change on the site's Ruijie Cloud (the web page and the app): ('success' or 'danger', message)."""
    action = form.get('action')
    kicked = []
    mac = _mac_norm(form.get('mac') or '')
    try:
        with ruijie.lane('page'):
            cloud = _ruijie_cloud(site)
            g = site.ruijie_group_id
            if action == 'reboot':
                sn = (form.get('sn') or '').strip()
                if sn not in {a['sn'] for a in cloud.device_list(g)}:
                    abort(404)
                cloud.reboot([sn])
                done = 'success', tr('Restarting the access point. Guests are back online in about 2 minutes.')
            elif action == 'wifi':
                tpl, nets = cloud.wifi(g)
                net = next((n for n in nets if str(n.get('id')) == form.get('ssid_id')), None)
                if net is None:
                    abort(404)
                name = (form.get('name') or '').strip()
                secure = form.get('security') == 'wpa2-psk'
                password = form.get('password') or ''
                if not 1 <= len(name.encode()) <= 32:
                    return 'danger', tr('The Wi-Fi name must be 1 to 32 characters.')
                if secure and not password and net.get('encryptionMode') == 'open':
                    return 'danger', tr('Enter a password of 8 to 63 characters, or keep the Wi-Fi open.')
                if secure and password and not 8 <= len(password) <= 63:
                    return 'danger', tr('Enter a password of 8 to 63 characters, or keep the Wi-Fi open.')
                net['ssidName'] = name
                net['enable'] = 'true' if form.get('enable') else 'false'
                net['ishidden'] = 'true' if form.get('hidden') else 'false'
                net['encryptionMode'] = 'wpa2-psk' if secure else 'open'
                if secure and password:
                    net['password'] = password
                elif not secure:
                    net['password'] = ''
                cloud.save_wifi(tpl, net)
                if site.ruijie_managed:
                    site.ruijie_ssid = name[:32]
                done = 'success', tr('Wi-Fi saved. The access points take it within a minute; phones on it reconnect.')
            elif action == 'block' and mac:
                _ruijie_block(site, cloud, mac, form.get('name') or '')
                kicked = _ruijie_enforce(site, cloud, cloud.logins(g), only_mac=mac)
                done = 'success', tr('{mac} is blocked on this Wi-Fi.', mac=mac.upper())
            elif action == 'unblock' and mac:
                _ruijie_unblock(site, cloud, mac)
                done = 'success', tr('{mac} can join again.', mac=mac.upper())
            elif action == 'kick' and mac:
                kicked = _ruijie_enforce(site, cloud, cloud.logins(g), only_mac=mac)
                done = 'success', tr('{n} logged out', n=len(kicked))
            elif action == 'free':
                kicked = _ruijie_enforce(site, cloud, cloud.logins(g), free=True)
                done = 'success', tr('{n} logged out', n=len(kicked))
            else:
                done = 'danger', tr('Enter a phone MAC address, like 8e:4a:3b:ef:71:6c.')
    except ruijie.RuijieError as e:
        db.session.rollback()
        return 'danger', tr('Ruijie Cloud did not do it: {error}', error=str(e))
    if kicked:                               # off the Online list now, not at the next read
        site.ruijie_clients = json.dumps([p for p in json.loads(site.ruijie_clients or '[]') if _mac_norm(p.get('mac')) not in kicked])
    db.session.commit()
    return done


@app.route('/sites/<int:site_id>/reyee', methods=['POST'])
@login_required
@role_required('admin')
def site_reyee_action(site_id):
    _check_csrf()
    site = _reyee_site_or_404(site_id)
    category, message = _reyee_do(site, request.form)
    flash(message, category)
    return redirect(url_for('site_reyee', site_id=site.id))


@app.route('/live/reyee', methods=['POST'])
@login_required
def live_reyee():
    """Reyee sites (Ruijie Cloud): log one phone out, block it, or log out every free login now."""
    _check_csrf()
    if not current_user.has_role('admin'):
        abort(403)
    site = Site.query.filter_by(id=request.form.get('site', type=int), tenant_id=tenant_id()).first()
    if site is None or not site.ruijie_ready or (current_site() and current_site().id != site.id):
        abort(404)
    action = request.form.get('action')
    mac = _mac_norm(request.form.get('mac') or '') if action in ('kick', 'block') else None
    if action not in ('kick', 'block', 'free') or (action != 'free' and not mac):
        abort(400)
    try:
        with ruijie.lane('page'):
            cloud = _ruijie_cloud(site)
            if action == 'block':
                _ruijie_block(site, cloud, mac, request.form.get('name') or '')
            kicked = _ruijie_enforce(site, cloud, cloud.logins(site.ruijie_group_id), only_mac=mac, free=action == 'free')
    except ruijie.RuijieError as e:
        return jsonify(ok=False, error=str(e)), 502
    if kicked:                               # off the Online list now, not at the next read
        site.ruijie_clients = json.dumps([p for p in json.loads(site.ruijie_clients or '[]') if _mac_norm(p.get('mac')) not in kicked])
    db.session.commit()
    return jsonify(ok=True, kicked=len(kicked))


@app.route('/api/live')
@login_required
def api_live():
    now = datetime.utcnow()
    _omada_sync_soon()
    midnight = _local_midnight_utc()
    cutoff = now - timedelta(minutes=LIVE_STALE_MINUTES)
    last_seen = func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime)

    tid = tenant_id()
    names = tenant_usernames(tid)
    view = _site_filters(tid, current_site())
    open_sessions = (view['sessions'](RadAcct.query)
                     .filter(RadAcct.acctstoptime.is_(None), last_seen >= cutoff)
                     .order_by(RadAcct.acctstarttime.desc()).limit(200).all())
    usernames = {s.username for s in open_sessions}
    vouchers = {v.code: v for v in scoped(Voucher).filter(Voucher.code.in_(usernames))} if usernames else {}
    phones = {}
    if vouchers:
        ids = [v.id for v in vouchers.values()]
        phones = {p.voucher_id: p.phone for p in Payment.query.filter(Payment.voucher_id.in_(ids))}
    nas_names = {n.nasname: n.shortname for n in scoped(Nas).all()}

    online = []
    for s in open_sessions:
        v = vouchers.get(s.username)
        down = s.acctoutputoctets or 0   # to the user
        up = s.acctinputoctets or 0      # from the user
        online.append({
            'user': s.username,
            'kind': 'voucher' if v else 'user',
            'plan': (v.plan.name if v and v.plan else s.groupname) or '',
            'phone': phones.get(v.id) if v else None,
            'expires': _iso(v.expires_at) if v else None,
            'mac': s.callingstationid or '',
            'ip': s.framedipaddress or '',
            'router': (_session_where(s, tid) if s.calledstationid else '') or nas_names.get(s.nasipaddress) or s.nasipaddress,
            'started': _iso(s.acctstarttime),
            'updated': _iso(s.acctupdatetime or s.acctstarttime),
            'seconds': s.acctsessiontime or 0,
            'down': down,
            'up': up,
        })

    # Reyee sites: the phones Ruijie Cloud lists are the online users (Ruijie doesn't keep data per code); a phone
    # shows its code once it has logged in through SafeNet's page (see guest_app_ruijie_link)
    reyee = [st for st in ([current_site()] if current_site() else tenant_sites(tid))
             if st.ruijie_clients and st.ruijie_clients_at and (now - st.ruijie_clients_at).total_seconds() < 300]
    if reyee:
        stations = {f'ruijie-{st.id}' for st in reyee}
        online = [o for o, s in zip(online, open_sessions) if s.calledstationid not in stations]
        on_phone = {_mac_norm(s.callingstationid): s for s in open_sessions if s.calledstationid in stations and s.callingstationid}
        for st in reyee:
            for ph in json.loads(st.ruijie_clients):
                s = on_phone.get(_mac_norm(ph.get('mac')))
                v = vouchers.get(s.username) if s else None
                since = _ms_utc(ph.get('since')) or now
                online.append({
                    'user': s.username if s else '', 'kind': 'voucher' if v else 'phone',
                    'plan': (v.plan.name if v and v.plan else '') or '', 'phone': phones.get(v.id) if v else None,
                    'expires': _iso(v.expires_at) if v else None,
                    'mac': str(ph.get('mac') or ''), 'ip': str(ph.get('ip') or ''),
                    'router': f"Reyee · {st.name} · {ph.get('ssid') or ''}".rstrip(' ·'), 'reyee_site': st.id,
                    'signal': ph.get('rssi'), 'started': _iso(since), 'updated': _iso(now),
                    # a phone with its code: the code's session adds up its data across reconnects
                    'seconds': int((now - since).total_seconds()),
                    'down': (s.acctoutputoctets or 0) if s else int(ph.get('down') or 0),
                    'up': (s.acctinputoctets or 0) if s else int(ph.get('up') or 0),
                })

    day_sessions = view['sessions'](RadAcct.query).filter(or_(RadAcct.acctstoptime.is_(None), RadAcct.acctstoptime >= midnight))
    usage = day_sessions.with_entities(
        func.coalesce(func.sum(RadAcct.acctoutputoctets), 0),
        func.coalesce(func.sum(RadAcct.acctinputoctets), 0)).one()
    paid_today = view['payments'](scoped(Payment)).filter(Payment.status == 'paid', Payment.paid_at >= midnight)
    cash_today = view['vouchers'](scoped(Voucher)).filter(Voucher.first_used_at >= midnight, Voucher.batch != 'online-payments')
    # Reyee phones not tied to a code yet: their traffic (since they came online) isn't in any session
    loose = [o for o in online if o.get('kind') == 'phone']
    stats = {
        'online': len(online),
        'down_today': int(usage[0]) + sum(o['down'] for o in loose),
        'up_today': int(usage[1]) + sum(o['up'] for o in loose),
        # login attempts aren't tied to a site: for one site, count its sessions started today
        'logins_today': (view['sessions'](RadAcct.query).filter(RadAcct.acctstarttime >= midnight).count() if current_site() else
                         RadPostAuth.query.filter(RadPostAuth.username.in_(names), RadPostAuth.authdate >= midnight,
                                                  RadPostAuth.reply == 'Access-Accept').count()),
        'rejects_today': 0 if current_site() else RadPostAuth.query.filter(RadPostAuth.username.in_(names), RadPostAuth.authdate >= midnight,
                                                                           RadPostAuth.reply != 'Access-Accept').count(),
        'online_revenue_today': float(paid_today.with_entities(func.coalesce(func.sum(Payment.amount), 0)).scalar()),
        'online_sales_today': paid_today.count(),
        'cash_revenue_today': float(cash_today.with_entities(func.coalesce(func.sum(Voucher.price), 0)).scalar()),
        'vouchers_activated_today': view['vouchers'](scoped(Voucher)).filter(Voucher.first_used_at >= midnight).count(),
        # only ones started lately: a guest who never entered the PIN leaves a payment pending for good
        'pending_payments': view['payments'](scoped(Payment)).filter(Payment.status == 'pending',
                                                                     Payment.created_at >= now - timedelta(minutes=10)).count(),
    }

    events = []
    for a in ([] if current_site() else RadPostAuth.query.filter(RadPostAuth.username.in_(names)).order_by(RadPostAuth.id.desc()).limit(30)):
        ok = a.reply == 'Access-Accept'
        events.append({'at': _iso(a.authdate), 'type': 'login' if ok else 'reject',
                       'text': f'{a.username} {"logged in" if ok else "was rejected"}'})
    for s in view['sessions'](RadAcct.query).order_by(RadAcct.radacctid.desc()).limit(30):
        events.append({'at': _iso(s.acctstarttime), 'type': 'start',
                       'text': f'{s.username} started a session on {s.calledstationid or s.nasipaddress}'})
        if s.acctstoptime:
            events.append({'at': _iso(s.acctstoptime), 'type': 'stop',
                           'text': f'{s.username} disconnected ({s.acctterminatecause or "stop"})'})
    for p in view['payments'](scoped(Payment)).order_by(Payment.id.desc()).limit(20):
        amount = f'{p.currency} {p.amount:,.0f}'
        events.append({'at': _iso(p.created_at), 'type': 'payment',
                       'text': f'{p.phone} requested {p.package_name} ({amount})'})
        if p.status == 'paid' and p.paid_at:
            events.append({'at': _iso(p.paid_at), 'type': 'paid',
                           'text': f'{p.phone} paid {amount} for {p.package_name}'})
        elif p.status in ('failed', 'review'):
            events.append({'at': _iso(p.updated_at), 'type': 'failed',
                           'text': f'{p.phone} payment {p.status}: {p.message or ""}'.strip()})
    events = sorted((e for e in events if e['at']), key=lambda e: e['at'], reverse=True)[:40]

    reyee_sites = [{'id': st.id, 'name': st.name, 'manage': url_for('site_reyee', site_id=st.id)}
                   for st in ([current_site()] if current_site() else tenant_sites(tid)) if st.ruijie_ready] \
        if current_user.has_role('admin') else []
    return jsonify(now=_iso(now), stats=stats, online=online, events=events, reyee=reyee_sites,
                   stale_minutes=LIVE_STALE_MINUTES)


# ---------------------------------------------------------------------------
# Accounts: signup, email verification, password reset
# ---------------------------------------------------------------------------
def _tokens(salt):
    return URLSafeTimedSerializer(app.config['SECRET_KEY'], salt=salt)


def _link(endpoint, **values):
    """Absolute link for emails; also works outside a request (reminder thread, CLI)."""
    if not has_request_context():
        with app.test_request_context(base_url=Config.PUBLIC_URL or 'http://localhost'):
            return url_for(endpoint, _external=True, **values)
    if Config.PUBLIC_URL:
        return Config.PUBLIC_URL + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


def _send_verification(admin):
    token = _tokens('verify-email').dumps({'id': admin.id, 'email': admin.email})
    return send_mail(admin.email, 'Confirm your SafeNet account',
                     f'Hi {admin.username},\n\nConfirm your email address to start using SafeNet:\n'
                     f'{_link("verify_email", token=token)}\n\nThe link expires in 3 days.\n')


def _unique_slug(name):
    base = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:40] or 'network'
    slug, n = base, 2
    while Tenant.query.filter_by(slug=slug).first():
        slug, n = f'{base}-{n}', n + 1
    return slug


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if not Config.SIGNUP_ENABLED:
        abort(404)
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    if agents.by_code(request.args.get('agent')):
        session['agent_code'] = agents.by_code(request.args['agent']).code
    agent = agents.visitor_agent()
    form = SignupForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        if _rate_limited('signup', f'ip:{_client_ip()}', 5, 60):
            flash(tr('Too many new accounts from this connection. Please try again in an hour.'), 'danger')
        elif Admin.query.filter_by(username=form.username.data).first():
            form.username.errors.append(tr('That username is taken.'))
        elif Admin.query.filter(func.lower(Admin.email) == email).first():
            form.email.errors.append(tr('An account with this email already exists. Log in or reset your password.'))
        else:
            _rate_hit('signup', f'ip:{_client_ip()}')
            tenant = Tenant(name=form.business_name.data.strip(), slug=_unique_slug(form.business_name.data),
                            status='trial', phone=(form.phone.data or '').strip() or None, agent_id=agent.id if agent else None,
                            trial_ends_at=datetime.utcnow() + timedelta(days=Config.TRIAL_DAYS))
            refresh_service_until(tenant)
            db.session.add(tenant)
            db.session.flush()
            owner = Admin(username=form.username.data, email=email, tenant_id=tenant.id, role='owner')
            owner.set_password(form.password.data)
            db.session.add(owner)
            db.session.commit()
            _send_verification(owner)
            return render_template('auth/verify_notice.html', email=email, form=EmailForm(email=email), new=True)
    return render_template('auth/signup.html', form=form, trial_days=Config.TRIAL_DAYS, agent=agent)


@app.route('/verify/<token>')
def verify_email(token):
    try:
        data = _tokens('verify-email').loads(token, max_age=3 * 86400)
    except SignatureExpired:
        flash(tr('That confirmation link has expired. Log in to get a new one.'), 'warning')
        return redirect(url_for('login'))
    except BadSignature:
        abort(404)
    admin = db.session.get(Admin, data.get('id'))
    if not admin or admin.email != data.get('email'):
        abort(404)
    if not admin.email_verified_at:
        admin.email_verified_at = datetime.utcnow()
        db.session.commit()
    flash(tr('Email confirmed. You can log in now.'), 'success')
    return redirect(url_for('login'))


@app.route('/verify/resend', methods=['POST'])
def resend_verification():
    form = EmailForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        if not (_rate_limited('mail', f'ip:{_client_ip()}', 5, 60) or _rate_limited('mail', f'to:{email}', 3, 60)):
            _rate_hit('mail', f'ip:{_client_ip()}', f'to:{email}')
            admin = Admin.query.filter(func.lower(Admin.email) == email).first()
            if admin and not admin.email_verified_at:
                _send_verification(admin)
    flash(tr('If that account is waiting for confirmation, we sent a new link.'), 'info')
    return redirect(url_for('login'))


@app.route('/forgot', methods=['GET', 'POST'])
def forgot_password():
    form = EmailForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        admin = None
        if not (_rate_limited('mail', f'ip:{_client_ip()}', 5, 60) or _rate_limited('mail', f'to:{email}', 3, 60)):
            _rate_hit('mail', f'ip:{_client_ip()}', f'to:{email}')
            admin = Admin.query.filter(func.lower(Admin.email) == email).first()
        if admin and admin.is_active:
            token = _tokens('reset-password').dumps({'id': admin.id, 'h': _reset_fingerprint(admin)})
            send_mail(admin.email, 'Reset your SafeNet password',
                      f'Hi {admin.username},\n\nReset your password here (valid for 1 hour):\n'
                      f'{_link("reset_password", token=token)}\n\nIf you did not ask for this, ignore this email.\n')
        flash(tr('If an account uses that email, we sent a reset link.'), 'info')
        return redirect(url_for('login'))
    return render_template('auth/forgot.html', form=form)


def _reset_fingerprint(admin):
    """Changes when the password changes; reveals nothing about the hash (unlike a piece of it)."""
    return hashlib.sha256(f'reset:{admin.password_hash}'.encode()).hexdigest()[:24]


@app.route('/reset/<token>', methods=['GET', 'POST'])
def reset_password(token):
    try:
        data = _tokens('reset-password').loads(token, max_age=3600)
    except (BadSignature, SignatureExpired):
        flash(tr('That reset link is invalid or has expired.'), 'warning')
        return redirect(url_for('forgot_password'))
    admin = db.session.get(Admin, data.get('id'))
    # The token carries a fingerprint of the old password, so it stops working once used
    if not admin or not hmac.compare_digest(_reset_fingerprint(admin), str(data.get('h') or '')):
        flash(tr('That reset link has already been used.'), 'warning')
        return redirect(url_for('forgot_password'))
    form = ResetPasswordForm()
    if form.validate_on_submit():
        admin.set_password(form.password.data)
        admin.email_verified_at = admin.email_verified_at or datetime.utcnow()
        db.session.commit()
        flash(tr('Password changed. You can log in now.'), 'success')
        return redirect(url_for('login'))
    return render_template('auth/reset.html', form=form)


# ---------------------------------------------------------------------------
# Tenant settings and team
# ---------------------------------------------------------------------------
def _ask_phone_change(tenant, wanted):
    """The business phone gets the withdrawal codes: the first one is saved, a change waits for the platform admin."""
    same = lambda a, b: (_normalize_tz_phone(a or '') or (a or '')) == (_normalize_tz_phone(b or '') or (b or ''))
    if not tenant.phone:
        tenant.phone = wanted or None
        return
    if not wanted or same(wanted, tenant.phone) or same(wanted, tenant.phone_pending):
        return                         # nothing new asked (the form shows the phone in use)
    tenant.phone_pending, tenant.phone_pending_at = wanted[:20], datetime.utcnow()
    for admin in Admin.query.filter_by(is_superadmin=True, is_active=True):
        send_mail(admin.email, f'Phone change request: {tenant.name}',
                  f'{tenant.name} asked to change its business phone from {tenant.phone} to {wanted}.\n'
                  f'Withdrawal codes go to this phone. Approve or reject it at {_link("platform_tenants")}\n')
    flash(tr('Your business phone change to {phone} is waiting for SafeNet to approve it. Until then, codes still go to {old}.',
             phone=wanted, old=tenant.phone), 'info')


@app.route('/platform/tenants/<int:tid>/phone', methods=['POST'])
@login_required
@superadmin_required
def platform_phone_change(tid):
    _check_csrf()
    tenant = db.session.get(Tenant, tid) or abort(404)
    if not tenant.phone_pending:
        return redirect(url_for('platform_tenants'))
    old, new = tenant.phone, tenant.phone_pending
    if request.form.get('action') == 'approve':
        tenant.phone = new
        flash(f'{tenant.name}: business phone changed to {new}.', 'success')
        for number in {_normalize_tz_phone(old or ''), _normalize_tz_phone(new)} - {None}:
            send_sms_async(number, f'SafeNet: the business phone of {tenant.name} is now {new}. Withdrawal codes go there. '
                                   f'If you did not ask for this, call SafeNet now.')
    else:
        flash(f'{tenant.name}: phone change to {new} rejected.', 'info')
        if _normalize_tz_phone(old or ''):
            send_sms_async(_normalize_tz_phone(old), f'SafeNet: the change of your business phone to {new} was not approved.')
    tenant.phone_pending = tenant.phone_pending_at = None
    db.session.commit()
    return redirect(url_for('platform_tenants'))


@app.route('/settings', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def tenant_settings():
    tenant = current_tenant()
    form = TenantSettingsForm(obj=tenant)
    if form.validate_on_submit():
        tenant.name = form.name.data.strip()
        _ask_phone_change(tenant, (form.phone.data or '').strip())
        tenant.hotspot_name = (form.hotspot_name.data or '').strip() or None
        tenant.support_phone = (form.support_phone.data or '').strip() or None
        tenant.currency = form.currency.data.strip().upper()
        tenant.terms = (form.terms.data or '').strip() or None
        tenant.block_tethering = form.block_tethering.data
        db.session.commit()
        flash(tr('Settings saved.'), 'success')
        return redirect(url_for('tenant_settings'))
    return render_template('settings.html', form=form, tenant=tenant)


def _manageable(member):
    """Can the current admin change this team member?"""
    if member.id == current_user.id or member.is_superadmin:
        return False
    if current_user.is_superadmin or current_user.role == 'owner':
        return member.role != 'owner'
    return member.role == 'staff'


@app.route('/team')
@login_required
@role_required('admin')
def team():
    members = scoped(Admin).order_by(Admin.created_at).all()
    return render_template('team/list.html', members=members, manageable=_manageable)


@app.route('/team/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_team_member():
    form = TeamMemberForm()
    if not (current_user.is_superadmin or current_user.role == 'owner'):
        form.role.choices = [c for c in form.role.choices if c[0] == 'staff']   # partners see the finances: owners only
    form.site_id.choices = [(0, tr('The whole business (all sites)'))] + [(x.id, tr('Only {site}', site=x.name)) for x in tenant_sites()]
    if form.validate_on_submit():
        if form.role.data != 'viewer' and _plan_limit_reached(current_tenant(), 'staff'):
            flash(tr('Your plan does not allow more staff accounts. Upgrade on the Billing page.'), 'warning')
            return redirect(url_for('team'))
        email = form.email.data.strip().lower()
        if Admin.query.filter_by(username=form.username.data).first():
            form.username.errors.append(tr('That username is taken.'))
        elif Admin.query.filter(func.lower(Admin.email) == email).first():
            form.email.errors.append(tr('That email already has an account.'))
        else:
            member = Admin(username=form.username.data, email=email, tenant_id=tenant_id(),
                           role=form.role.data, email_verified_at=datetime.utcnow(),
                           site_id=(form.site_id.data or None) if form.role.data == 'viewer' else None)
            member.set_password(form.password.data)
            db.session.add(member)
            db.session.commit()
            send_mail(email, f'You were added to {current_tenant().name} on SafeNet',
                      f'Hi {member.username},\n\n{current_user.username} added you to {current_tenant().name}.\n'
                      f'Log in at {_link("login")} with username "{member.username}" and the temporary '
                      f'password they gave you, then change it with "Forgot password".\n')
            flash(tr('{name} added as a partner (view only).', name=member.username) if member.role == 'viewer' else
                  tr('{name} added as staff.', name=member.username) if member.role == 'staff' else
                  tr('{name} added as admin.', name=member.username) if member.role == 'admin' else
                  tr('{name} added as {role}.', name=member.username, role=member.role), 'success')
            return redirect(url_for('team'))
    return render_template('team/form.html', form=form)


@app.route('/team/<int:member_id>/toggle', methods=['POST'])
@login_required
@role_required('admin')
def toggle_team_member(member_id):
    _check_csrf()
    member = owned_or_404(Admin, member_id)
    if not _manageable(member):
        abort(403)
    member.is_active = not member.is_active
    db.session.commit()
    flash(tr('{name} enabled.', name=member.username) if member.is_active else tr('{name} disabled.', name=member.username), 'success')
    return redirect(url_for('team'))


@app.route('/team/<int:member_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_team_member(member_id):
    _check_csrf()
    member = owned_or_404(Admin, member_id)
    if not _manageable(member):
        abort(403)
    name = member.username
    db.session.delete(member)
    db.session.commit()
    flash(tr('{name} removed from the team.', name=name), 'success')
    return redirect(url_for('team'))


# ---------------------------------------------------------------------------
# Gateways (SafeNet gateway boxes, authenticated by API key)
# ---------------------------------------------------------------------------
SITE_ITEMS = {'gateway': Gateway, 'router': Router, 'nas': Nas, 'package': Package}
_server_ip_cache = {}


def _server_ip():
    """Public IP of SafeNet (access points allow it before guests log in)."""
    host = urlparse(Config.WIFIDOG_BASE).hostname or Config.WG_ENDPOINT
    if host not in _server_ip_cache:
        try:
            _server_ip_cache[host] = socket.gethostbyname(host)
        except OSError:
            return ''
    return _server_ip_cache[host]


def _site_from_form():
    sid = request.form.get('site_id', type=int)
    site = Site.query.filter_by(id=sid, tenant_id=tenant_id()).first() if sid else None
    return site or site_for_new_things()


def _safe_back(default):
    ref = request.referrer or ''
    path = urlparse(ref).path if urlparse(ref).netloc in ('', request.host) else ''
    return path if path.startswith('/') and not path.startswith('//') else default


@app.route('/sites')
@login_required
def sites_page():
    tid = tenant_id()
    items = tenant_sites(tid)
    midnight = _local_midnight_utc()
    month_start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = []
    for site in items:
        view = _site_filters(tid, site)
        here = or_(Gateway.site_id == site.id, *([Gateway.site_id.is_(None)] if site.id == items[0].id else []))  # no site: the main site
        rows.append({'site': site, 'gateways': scoped(Gateway).filter(here).count(),
                     'routers': scoped(Router).filter_by(site_id=site.id).count(),
                     'packages': scoped(Package).filter_by(site_id=site.id).count(),
                     'online': view['sessions'](RadAcct.query.filter(RadAcct.acctstoptime.is_(None),
                               func.coalesce(RadAcct.acctupdatetime, RadAcct.acctstarttime) >= datetime.utcnow() - timedelta(minutes=LIVE_STALE_MINUTES))).count(),
                     'today': _collected(tid, site, midnight), 'month': _collected(tid, site, month_start),
                     'ruijie': _ruijie_status(site) if site.ruijie_cloud_url else None})
    plan = current_tenant().billing_plan
    return render_template('sites.html', omada_dashboard_url=Config.OMADA_DASHBOARD_URL,
                           omada_password=secretbox.decrypt(current_tenant().omada_password_enc) if current_tenant().omada_password_enc and current_user.has_role('admin') else '', rows=rows, currency=current_tenant().currency,
                           limit=plan.max_sites if plan else None, omada_hosted=_omada_hosted_available(),
                           omada_host=Config.OMADA_HOSTED_HOST, wifidog_base=Config.WIFIDOG_BASE,
                           wifidog_host=urlparse(Config.WIFIDOG_BASE).hostname, wifidog_port=urlparse(Config.WIFIDOG_BASE).port or 80,
                           omada_openapi=_omada_openapi_available(),
                           server_ip=_server_ip(), now=datetime.utcnow(), ruijie_clouds=ruijie.CLOUDS,
                           ruijie_by_safenet=_platform_ruijie() is not None, hotspot_kinds=HOTSPOT_KINDS,
                           unifi_hosted=_unifi_hosted_available(), unifi_inform_url=Config.UNIFI_INFORM_URL, unifi_portal_host=Config.UNIFI_PORTAL_HOST, unifi_portal_ip=_unifi_portal_ip(),
                           tenant_radius_secret=current_tenant().radius_secret if current_user.has_role('admin') else '')


@app.route('/sites/add', methods=['POST'])
@login_required
@role_required('admin')
def add_site():
    _check_csrf()
    name = (request.form.get('name') or '').strip()[:64]
    if not name:
        flash(tr('Give the site a name.'), 'danger')
    elif _plan_limit_reached(current_tenant(), 'sites'):
        flash(tr('Your plan does not allow more sites. Upgrade on the Billing page.'), 'warning')
    else:
        site = Site(tenant_id=tenant_id(), name=name, location=(request.form.get('location') or '').strip()[:128] or None)
        db.session.add(site)
        db.session.commit()
        session['site_id'] = site.id
        flash(tr('Site "{name}" added and selected. New gateways, routers and vouchers now go to it.', name=name), 'success')
    return redirect(url_for('sites_page'))


@app.route('/sites/<int:site_id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_site(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    name = (request.form.get('name') or '').strip()[:64]
    if name:
        site.name = name
        site.location = (request.form.get('location') or '').strip()[:128] or None
        if 'wifi_ssid' in request.form:
            ssid, password = request.form.get('wifi_ssid', '').strip()[:32], request.form.get('wifi_password', '')
            if password and not 8 <= len(password) <= 63:
                flash(tr('A Wi-Fi password has 8 to 63 characters. Leave it empty for an open network.'), 'danger')
                return redirect(url_for('sites_page'))
            site.wifi_ssid, site.wifi_password = ssid or None, (password[:63] if ssid else None) or None
        db.session.commit()
        flash(tr('Site "{name}" saved.', name=name), 'success')
    return redirect(url_for('sites_page'))


PAPER_SIZES = {'A5': (148, 210), 'A4': (210, 297), 'A3': (297, 420), 'A2': (420, 594), 'Letter': (216, 279)}   # mm, portrait


def _wifi_qr_text(ssid, password=None):
    """What phones' cameras read as 'join this Wi-Fi' (special characters escaped)."""
    esc = lambda s: re.sub(r'([\\;,:"])', r'\\\1', s)
    return f'WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};;' if password else f'WIFI:T:nopass;S:{esc(ssid)};;'


def _site_ssid(site):
    """The guest Wi-Fi name: set on the site, made by SafeNet (Omada), or the one Reyee guests are on (Ruijie Cloud)."""
    if site.join_ssid:
        return site.join_ssid
    try:
        names = [p.get('ssid') for p in json.loads(site.ruijie_clients or '[]') if p.get('ssid')]
    except ValueError:
        names = []
    return max(set(names), key=names.count) if names else ''


@app.route('/sites/<int:site_id>/wifi-qr', methods=['GET', 'POST'])
@login_required
@role_required('staff')
def wifi_qr(site_id):
    """Printable 'scan to join our Wi-Fi' QR codes for a site: an A4 poster, or table cards (?layout=cards).
    When SafeNet doesn't know the Wi-Fi name (MikroTik, Ruijie RG-AP, gateway box), it asks for it first."""
    site = owned_or_404(Site, site_id)
    if request.method == 'POST':
        _check_csrf()
        if not current_user.has_role('admin'):
            abort(403)
        ssid, password = request.form.get('wifi_ssid', '').strip()[:32], request.form.get('wifi_password', '')
        if not ssid:
            flash(tr('Enter the Wi-Fi name guests join.'), 'warning')
        elif password and not 8 <= len(password) <= 63:
            flash(tr('A Wi-Fi password has 8 to 63 characters. Leave it empty for an open network.'), 'danger')
        else:
            site.wifi_ssid, site.wifi_password = ssid, password[:63] or None
            db.session.commit()
        return redirect(url_for('wifi_qr', site_id=site.id))
    ssid = _site_ssid(site)
    if not ssid:
        return render_template('wifi_qr_setup.html', site=site)
    tenant = current_tenant()
    cfg = portal_config(tenant)
    hs = _hotspot_settings(tenant)
    th = portal_ui.theme(cfg)
    packages = [{'name': p.name, 'price': f'{p.currency} {p.price:,.0f}', 'validity': format_minutes(p.validity_minutes),
                 'description': p.description or '', 'amount': p.price}
                for p in _site_packages(Package.query.filter_by(tenant_id=tenant.id, is_active=True, show_on_portal=True), site.id)
                .order_by(Package.sort_order, Package.price).limit(9)] if paylib.is_ready(_tenant_account(tenant)) else []
    networks = [{'name': n['name'], 'logo': url_for('static', filename='img/' + portal_ui.NETWORKS[n['id']]['logo']) + f'?v={portal_ui.LOGOS_VERSION}'}
                for n in payment_networks(tenant) if n['id'] in portal_ui.NETWORKS]
    size = request.args.get('size') if request.args.get('size') in PAPER_SIZES else 'A4'
    title = hs['name'] if re.search(r'wi-?fi', hs['name'] or '', re.I) else f"{hs['name']} Wi-Fi"    # not "SafeNet WIFI Wi-Fi"
    return render_template('wifi_qr.html', site=site, ssid=ssid, password=site.wifi_password,
                           qr_text=_wifi_qr_text(ssid, site.wifi_password), name=hs['name'], title=title, support=hs['support'],
                           color=th['color'], dark=th['dark'], app_url=_guest_app_link(tenant),
                           layout='cards' if request.args.get('layout') == 'cards' else 'poster',
                           packages=packages if request.args.get('packages') != '0' else [], has_packages=bool(packages),
                           networks=networks, size=size, paper=PAPER_SIZES[size], sizes=PAPER_SIZES,
                           from_price=min(packages, key=lambda p: p['amount'])['price'] if packages else None,
                           logo_url=url_for('portal_logo', slug=tenant.slug, v=cfg['logo_version']) if cfg.get('logo_version') else None)


def _omada_tenant_site_ids(tenant):
    return [s.omada_site_id for s in Site.query.filter(Site.tenant_id == tenant.id, Site.omada_hosted.is_(True), Site.omada_site_id.isnot(None))]


def _omada_login_sync(tenant, api=None, password=None):
    """Give the business's controller login exactly its own sites (and a new password if given)."""
    api = api or _openapi_admin()
    if api is None:
        raise omada.OmadaError('controller administrator access is not set')
    api.update_business_user(tenant.omada_user_id, tenant.omada_login, api.ensure_business_role(),
                             _omada_tenant_site_ids(tenant), password=password)


@app.route('/sites/omada-login', methods=['POST'])
@login_required
@role_required('admin')
def omada_login_setting():
    """Advanced: the business's own login to SafeNet's Omada Controller (its sites only): create it or set a new password."""
    _check_csrf()
    tenant = current_tenant()
    back = redirect(url_for('sites_page') + '#omada-dashboard')
    site_ids = _omada_tenant_site_ids(tenant)
    if not site_ids or not _omada_hosted_available():
        flash(tr('Set up your access points on SafeNet\'s Omada Controller first.'), 'warning')
        return back
    api = _openapi_admin()
    if api is None:
        flash(tr('Omada logins for businesses are not switched on yet. The SafeNet team has to connect the controller first.'), 'warning')
        return back
    password = omada.business_password()
    try:
        if tenant.omada_user_id:
            _omada_login_sync(tenant, api, password=password)
        else:
            role_id = api.ensure_business_role()
            base = re.sub(r'[^a-z0-9-]', '', f'sn-{tenant.slug}'.lower())[:40] or f'sn-{tenant.id}'
            for name in (base, f'{base}-{secrets.token_hex(2)}'):
                try:
                    user_id = api.create_business_user(name, password, role_id, site_ids)
                    break
                except omada.OmadaError as e:
                    if name != base:
                        raise
                    log.info('omada: login %s not created (%s), trying another name', name, e)
            tenant.omada_login, tenant.omada_user_id = name, user_id
    except omada.OmadaError as e:
        db.session.rollback()
        flash(tr("The Omada Controller didn't accept this: {error}", error=str(e)), 'danger')
        return back
    tenant.omada_password_enc = secretbox.encrypt(password)
    db.session.commit()
    flash(tr('Your Omada login is ready. Keep the password private.'), 'success')
    return back


@app.route('/sites/<int:site_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_site(site_id):
    _check_csrf()
    site = owned_or_404(Site, site_id)
    others = [x for x in tenant_sites() if x.id != site.id]
    if not others:
        flash(tr('You need at least one site.'), 'warning')
        return redirect(url_for('sites_page'))
    target = others[0]
    for model in (Gateway, Router, Nas, Payment, Voucher):
        scoped(model).filter_by(site_id=site.id).update({'site_id': target.id}, synchronize_session=False)
    scoped(Package).filter_by(site_id=site.id).update({'site_id': target.id}, synchronize_session=False)
    if session.get('site_id') == site.id:
        session.pop('site_id', None)
    db.session.delete(site)
    db.session.commit()
    flash(tr('Site "{name}" deleted. Its devices, packages and sales moved to "{target}".', name=site.name, target=target.name), 'success')
    return redirect(url_for('sites_page'))


@app.route('/sites/switch', methods=['POST'])
@login_required
def switch_site():
    _check_csrf()
    sid = request.form.get('site_id', type=int)
    if sid and Site.query.filter_by(id=sid, tenant_id=tenant_id()).first():
        session['site_id'] = sid
    else:
        session.pop('site_id', None)
    if request.form.get('to') == 'dashboard':
        return redirect(url_for('dashboard'))
    return redirect(_safe_back(url_for('dashboard')))


@app.route('/sites/assign', methods=['POST'])
@login_required
@role_required('admin')
def assign_site():
    """Move a gateway, router, RADIUS client or package to another site."""
    _check_csrf()
    model = SITE_ITEMS.get(request.form.get('kind'))
    if not model:
        abort(400)
    item = owned_or_404(model, request.form.get('id', type=int))
    sid = request.form.get('site_id', type=int)
    if sid:
        item.site_id = owned_or_404(Site, sid).id
    elif model is Package:
        item.site_id = None                     # sold at every site
    else:
        abort(400)
    if model is Router and item.nas:
        item.nas.site_id = item.site_id
    db.session.commit()
    flash(tr('Site updated.'), 'success')
    return redirect(_safe_back(url_for('sites_page')))


@app.route('/gateways')
@login_required
@role_required('admin')
def gateways():
    items = scoped(Gateway).order_by(Gateway.created_at.desc()).all()
    return render_template('gateways/list.html', gateways=items, form=GatewayForm(), now=datetime.utcnow())


def _new_gateway(name, site):
    key = 'sgw_' + secrets.token_urlsafe(32)
    gw = Gateway(tenant_id=tenant_id(), name=name, key_prefix=key[:8], key_hash=_hash_key(key), site_id=site.id)
    db.session.add(gw)
    db.session.commit()
    return gw, key


@app.route('/gateways/add', methods=['POST'])
@login_required
@role_required('admin')
def add_gateway():
    form = GatewayForm()
    if _plan_limit_reached(current_tenant(), 'gateways'):
        flash(tr('Your plan does not allow more gateways. Upgrade on the Billing page.'), 'warning')
        return redirect(url_for('gateways'))
    if not form.validate_on_submit():
        flash(tr('Give the gateway a name.'), 'danger')
        return redirect(url_for('gateways'))
    gw, key = _new_gateway(form.name.data.strip(), _site_from_form())
    # The key is shown once and never stored in plain text
    return render_template('gateways/created.html', gateway=gw, key=key,
                           api_url=Config.PUBLIC_URL or request.host_url.rstrip('/'))


@app.route('/gateways/<int:gateway_id>/revoke', methods=['POST'])
@login_required
@role_required('admin')
def revoke_gateway(gateway_id):
    _check_csrf()
    gw = owned_or_404(Gateway, gateway_id)
    gw.is_active = False
    db.session.commit()
    flash(tr('Gateway "{name}" disabled. Its key no longer works.', name=gw.name), 'success')
    return redirect(url_for('gateways'))


@app.route('/gateways/<int:gateway_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_gateway(gateway_id):
    _check_csrf()
    gw = owned_or_404(Gateway, gateway_id)
    name = gw.name
    db.session.delete(gw)
    db.session.commit()
    flash(tr('Gateway "{name}" deleted.', name=name), 'success')
    return redirect(url_for('gateways'))


# ---------------------------------------------------------------------------
# Platform (super-admin)
# ---------------------------------------------------------------------------
@app.route('/platform/tenants')
@login_required
@superadmin_required
def platform_tenants():
    tenants = Tenant.query.order_by(Tenant.created_at.desc()).all()
    count = lambda model: dict(db.session.query(model.tenant_id, func.count()).group_by(model.tenant_id).all())
    revenue = dict(db.session.query(Payment.tenant_id, func.coalesce(func.sum(Payment.amount), 0))
                   .filter(Payment.status == 'paid').group_by(Payment.tenant_id).all())
    owners = {a.tenant_id: a for a in Admin.query.filter_by(role='owner').order_by(Admin.id.desc())}
    mine = db.session.get(Tenant, current_user.tenant_id) if current_user.tenant_id and not session.get('impersonator_id') else None
    balances = {t.id: tenant_balance(t.id)[0] for t in tenants}
    totals = {}            # per currency: what all businesses hold with SafeNet, and their sales
    for t in tenants:
        row = totals.setdefault(t.currency or 'TZS', {'held': Decimal(0), 'owing': Decimal(0), 'with_money': 0, 'sales': Decimal(0)})
        b = balances[t.id]
        if b > 0:
            row['held'] += b
            row['with_money'] += 1
        elif b < 0:
            row['owing'] += -b
        row['sales'] += Decimal(str(revenue.get(t.id, 0)))
    return render_template('platform/tenants.html', my_business=mine, tenants=tenants, users=count(RadUser), totals=totals,
                           vouchers=count(Voucher), gateways=count(Gateway), nas=count(Nas),
                           revenue=revenue, owners=owners, now=datetime.utcnow(),
                           default_fee=Config.PLATFORM_FEE_PERCENT, balances=balances,
                           billing_of=billing_state)


@app.route('/platform/tenants/<int:tid>/status', methods=['POST'])
@login_required
@superadmin_required
def platform_tenant_status(tid):
    _check_csrf()
    tenant = db.get_or_404(Tenant, tid)
    action = request.form.get('action')
    if action in ('activate', 'comp'):            # complimentary: no end date
        tenant.status, tenant.paid_until = 'active', None
        refresh_service_until(tenant)
    elif action == 'resume':                      # lift a suspension, keep dates
        tenant.status = 'active' if tenant.paid_until else 'trial'
        refresh_service_until(tenant)
    elif action == 'add_month':                   # e.g. paid in cash
        start, end = extend_subscription(tenant, 1)
        db.session.add(SubscriptionPayment(tenant_id=tenant.id, plan_name=tenant.billing_plan.name if tenant.billing_plan else None,
                                           months=1, amount=tenant.billing_plan.price if tenant.billing_plan else 0,
                                           method='manual', status='paid', reference='SBM' + secrets.token_hex(5).upper(),
                                           period_start=start, period_end=end, paid_at=datetime.utcnow(),
                                           created_by_id=current_user.id))
    elif action == 'suspend':
        if tenant.slug == migrations.DEFAULT_TENANT_SLUG:
            abort(400)
        tenant.status = 'suspended'
        names = {n for (n,) in db.session.execute(tenant_usernames(tenant.id))}
        for (name,) in db.session.query(RadAcct.username).filter(RadAcct.username.in_(names),
                                                                  RadAcct.acctstoptime.is_(None)).distinct():
            disconnect_subscriber(tenant.id, name)
    elif action == 'extend':
        base = max(tenant.trial_ends_at or datetime.utcnow(), datetime.utcnow())
        tenant.status, tenant.trial_ends_at, tenant.paid_until = 'trial', base + timedelta(days=Config.TRIAL_DAYS), None
        refresh_service_until(tenant)
    elif action == 'verify':
        for a in Admin.query.filter_by(tenant_id=tenant.id, email_verified_at=None):
            a.email_verified_at = datetime.utcnow()
    else:
        abort(400)
    _account_action_alert(tenant, action)
    db.session.commit()
    flash(f'{tenant.name}: {action} done.', 'success')
    return redirect(url_for('platform_tenants'))


def _account_action_alert(tenant, action):
    """The platform team changed a business's account: tell its people."""
    until = tenant.paid_until if action == 'add_month' else tenant.trial_ends_at
    day = f'{until:%d %b %Y}' if until else ''
    texts = {
        'resume': {'en': ('Your SafeNet account is active again', 'Your Wi-Fi and SafeNet work as before.'),
                   'sw': ('Akaunti yako ya SafeNet imerudi', 'Wi-Fi na SafeNet zinafanya kazi kama awali.')},
        'add_month': {'en': ('A month added to your SafeNet plan', f'Paid until {day}.'),
                      'sw': ('Mwezi umeongezwa kwenye kifurushi chako', f'Kimelipiwa hadi {day}.')},
        'extend': {'en': ('Your SafeNet trial was extended', f'It now ends on {day}.'),
                   'sw': ('Muda wa majaribio umeongezwa', f'Sasa unaisha {day}.')},
        'suspend': {'en': ('Your SafeNet account is paused', 'Guests cannot log in for now. Contact SafeNet to restore it.'),
                    'sw': ('Akaunti yako ya SafeNet imesitishwa', 'Wateja hawawezi kuingia kwa sasa. Wasiliana na SafeNet kuirudisha.')},
    }.get(action)
    if texts:
        notify(tenant.id, 'billing', texts, link='billing')


@app.route('/platform/switch/<int:tid>', methods=['POST'])
@login_required
@superadmin_required
def platform_switch(tid):
    _check_csrf()
    tenant = db.get_or_404(Tenant, tid)
    session['tenant_id'] = tenant.id
    session.pop('site_id', None)
    flash(f'You are now managing {tenant.name}.', 'info')
    return redirect(url_for('earnings' if request.form.get('next') == 'earnings' else 'dashboard'))


@app.route('/platform/separate', methods=['POST'])
@login_required
@superadmin_required
def platform_separate():
    """Make the platform admin's own login platform-only: the business it belonged to gets its own owner login
    (typed here). Sites, vouchers, sales and balance stay with the business."""
    _check_csrf()
    if session.get('impersonator_id') or not current_user.tenant_id:
        return redirect(url_for('platform_tenants'))
    tenant = db.session.get(Tenant, current_user.tenant_id)
    username = (request.form.get('username') or '').strip().lower()[:64]
    email = (request.form.get('email') or '').strip().lower()[:120]
    password = request.form.get('password') or ''
    problem = None
    if not re.fullmatch(r'[a-z0-9._-]{3,64}', username):
        problem = 'Choose a username of 3 or more letters or numbers (no spaces).'
    elif '@' not in email:
        problem = 'Enter an email address for the business login.'
    elif len(password) < 10:
        problem = 'The password needs at least 10 characters.'
    elif Admin.query.filter(or_(func.lower(Admin.username) == username, func.lower(Admin.email) == email)).first():
        problem = 'That username or email is already used by another login.'
    if problem:
        flash(problem, 'danger')
        return redirect(url_for('platform_tenants') + '#separate')
    owner = Admin(username=username, email=email, tenant_id=tenant.id, role='owner', is_superadmin=False,
                  email_verified_at=datetime.utcnow(), language=current_user.language)
    owner.set_password(password)
    db.session.add(owner)
    current_user.tenant_id = None           # platform only from now on
    session.pop('tenant_id', None); session.pop('site_id', None)
    db.session.commit()
    app.logger.info('platform admin %s is now platform-only; %s got owner login %s', current_user.username, tenant.name, username)
    flash(f'Done. Your login is now for the platform only. {tenant.name} has its own owner login "{username}": '
          f'log in with it to run your Wi-Fi business, or use "Log in as owner" here.', 'success')
    return redirect(url_for('platform_tenants'))


@app.route('/platform/impersonate/<int:tid>', methods=['POST'])
@login_required
@superadmin_required
def impersonate(tid):
    """Log in as the tenant's owner to see exactly what they see, without their password."""
    _check_csrf()
    tenant = db.get_or_404(Tenant, tid)
    owner = Admin.query.filter_by(tenant_id=tenant.id, role='owner', is_superadmin=False) \
        .order_by(Admin.is_active.desc(), Admin.id).first()
    if not owner:
        flash(f'{tenant.name} has no owner account to log in as. Use Manage instead.', 'warning')
        return redirect(url_for('platform_tenants'))
    admin_id = current_user.id
    app.logger.info('platform admin %s logged in as %s (%s)', current_user.username, owner.username, tenant.name)
    session.pop('tenant_id', None); session.pop('site_id', None)
    login_user(owner)
    session['impersonator_id'] = admin_id
    flash(f'You are logged in as {owner.username}, the owner of {tenant.name}.', 'info')
    return redirect(url_for('dashboard'))


@app.route('/platform/impersonate/stop', methods=['POST'])
@login_required
def stop_impersonating():
    _check_csrf()
    return _end_impersonation()


def _end_impersonation():
    admin = db.session.get(Admin, session.pop('impersonator_id', 0) or 0)
    if not admin or not admin.is_superadmin or not admin.is_active:
        logout_user()
        return redirect(url_for('login'))
    session.pop('site_id', None)
    login_user(admin)
    flash('Back to your platform account.', 'info')
    return redirect(url_for('platform_tenants'))


@app.route('/platform/switch-back', methods=['POST'])
@login_required
@superadmin_required
def platform_switch_back():
    _check_csrf()
    session.pop('tenant_id', None); session.pop('site_id', None)
    return redirect(url_for('platform_tenants'))


# ---------------------------------------------------------------------------
# Expenses: what a business spent on its sites, against what they earned (money in, money out, paid back)
# ---------------------------------------------------------------------------
def _expense_categories():
    """Every category (key, name): the general ones, then the maintenance ones."""
    return _expense_general() + _expense_maintenance()


def _expense_general():
    return [('equipment', tr('Equipment (routers, access points)')), ('installation', tr('Installation and labour')),
            ('materials', tr('Cables and materials')), ('printing', tr('Posters and printing')),
            ('internet', tr('Internet bill')), ('power', tr('Electricity')), ('rent', tr('Rent and site fees')),
            ('transport', tr('Transport')), ('salaries', tr('Salaries and commissions')),
            ('marketing', tr('Advertising')), ('other', tr('Other'))]


def _expense_maintenance():
    return [('fix_internet', tr('Internet problem (line, provider, modem)')), ('fix_ap', tr('Access point or router problem')),
            ('fix_power', tr('Power problem (UPS, battery, wiring)')), ('parts', tr('Materials and spare parts')),
            ('technician', tr('Technician charges')), ('repairs', tr('Other repair'))]


def _expense_kinds():
    return [('one_time', tr('One time')), ('recurring', tr('Recurring')), ('maintenance', tr('Maintenance'))]


def _expense_repeats():
    return [('month', tr('Every month')), ('year', tr('Every year'))]


EXPENSE_KIND_ICONS = {'one_time': 'bi-bag', 'recurring': 'bi-arrow-repeat', 'maintenance': 'bi-tools'}


def _expense_kind_name(e):
    names = dict(_expense_kinds())
    if e.kind == 'recurring' and e.repeat_every and not e.repeat_of_id:
        return f"{names['recurring']} ({dict(_expense_repeats()).get(e.repeat_every, '').lower()})"
    return names.get(e.kind, names['one_time'])


def _add_months(day, months):
    """The same day `months` later (the 31st becomes the month's last day)."""
    y, m = divmod(day.month - 1 + months, 12)
    y, m = day.year + y, m + 1
    return day.replace(year=y, month=m, day=min(day.day, calendar.monthrange(y, m)[1]))


def _next_repeat(e, after):
    """The first payment day of recurring expense e that is later than `after`."""
    step = 12 if e.repeat_every == 'year' else 1
    for n in range(1, 1201):
        day = _add_months(e.spent_on, n * step)
        if day > after:
            return day
    return None


def _set_repeat_next(e):
    """After the repeating expense is saved: carry on after the last payment already added (or the first one)."""
    if e.kind != 'recurring' or not e.repeat_every or e.repeat_of_id:
        e.repeat_next = None
        return
    last = db.session.query(func.max(Expense.spent_on)).filter(Expense.repeat_of_id == e.id).scalar() if e.id else None
    e.repeat_next = _next_repeat(e, max(e.spent_on, last) if last else e.spent_on)


def _add_expense_repeats(tid):
    """Add the payments of recurring expenses that have come due. Each payment is added once: deleting one doesn't
    bring it back (repeat_next moves on), and two workers can't add the same one (unique repeat_of_id + date)."""
    done = g.setdefault('expense_repeats', set()) if has_request_context() else set()
    if tid in done:
        return
    done.add(tid)
    today = (datetime.utcnow() + _local_offset()).date()
    rules = Expense.query.filter(Expense.tenant_id == tid, Expense.kind == 'recurring', Expense.repeat_of_id.is_(None),
                                 Expense.repeat_every.in_(('month', 'year')), Expense.repeat_next <= today).all()
    for e in rules:
        for _ in range(120):                        # at most 10 years of months at once
            day = e.repeat_next
            if not day or day > today or (e.repeat_ends and day > e.repeat_ends):
                break
            try:
                with db.session.begin_nested():
                    db.session.add(Expense(tenant_id=e.tenant_id, site_id=e.site_id, spent_on=day, category=e.category,
                                           description=e.description, paid_to=e.paid_to, amount=e.amount, kind='recurring',
                                           repeat_of_id=e.id, created_by_id=e.created_by_id))
            except IntegrityError:                  # another worker added it first
                pass
            e.repeat_next = _next_repeat(e, day)
    if rules:
        db.session.commit()


def _can_see_expenses():
    return current_user.has_role('admin') or current_user.is_viewer


_MONEY_KEYS = ('sales', 'online', 'cash', 'fees', 'sms', 'plan', 'spent')


def _money_by_month(tid, site):
    """{'YYYY-MM': {sales, fees, sms, plan, spent}} for one site (None = the whole business), in local months.
    sales: what customers paid (mobile money + cash vouchers first used); fees, sms, plan: what SafeNet charged;
    spent: expenses recorded by hand (a site's own; the whole business: every expense)."""
    _add_expense_repeats(tid)
    offset = _local_offset()
    months = {}
    row = lambda when: months.setdefault((when + offset).strftime('%Y-%m'), dict.fromkeys(_MONEY_KEYS, Decimal(0)))
    view = _site_filters(tid, site)
    pays = view['payments'](db.session.query(Payment.paid_at, Payment.amount, Payment.fee_amount, Payment.provider_account)
                            .filter(Payment.tenant_id == tid, Payment.status == 'paid', Payment.paid_at.isnot(None)))
    for when, amount, fee, account in pays:
        r = row(when)
        r['sales'] += Decimal(str(amount or 0))
        r['online'] += Decimal(str(amount or 0))
        if account == 'platform':
            r['fees'] += Decimal(str(fee or 0))
    cash = view['vouchers'](db.session.query(Voucher.first_used_at, Voucher.price).filter(
        Voucher.tenant_id == tid, Voucher.first_used_at.isnot(None), Voucher.price.isnot(None),
        or_(Voucher.batch.is_(None), Voucher.batch != 'online-payments')))
    for when, price in cash:
        r = row(when)
        r['sales'] += Decimal(str(price or 0))
        r['cash'] += Decimal(str(price or 0))
    sms = db.session.query(SmsCharge.created_at, SmsCharge.amount).filter(SmsCharge.tenant_id == tid)
    for when, amount in (sms.filter(SmsCharge.site_id == site.id) if site else sms):
        row(when)['sms'] += Decimal(str(amount or 0))
    if site is None:            # the SafeNet plan is for the whole business (its bill's SMS are counted above)
        for when, amount, sms_part, fee in db.session.query(SubscriptionPayment.created_at, SubscriptionPayment.amount,
                                                             SubscriptionPayment.sms_amount, SubscriptionPayment.fee_amount) \
                .filter(SubscriptionPayment.tenant_id == tid, SubscriptionPayment.status == 'paid'):
            row(when)['plan'] += Decimal(str(amount or 0)) - Decimal(str(sms_part or 0)) + Decimal(str(fee or 0))
    spent = db.session.query(Expense.spent_on, Expense.amount).filter(Expense.tenant_id == tid)
    for day, amount in (spent.filter(Expense.site_id == site.id) if site else spent):
        months.setdefault(day.strftime('%Y-%m'), dict.fromkeys(_MONEY_KEYS, Decimal(0)))['spent'] += Decimal(str(amount))
    return months


def _expense_period(period):
    """(first day, day after the last) in local dates for a period name, or (None, None) for all time."""
    today = (datetime.utcnow() + _local_offset()).date()
    month = today.replace(day=1)
    if period == 'month':
        return month, None
    if period == 'last_month':
        return (month - timedelta(days=1)).replace(day=1), month
    if period == 'year':
        return today.replace(month=1, day=1), None
    if period == '12m':
        y, m = (month.year, month.month - 11) if month.month > 11 else (month.year - 1, month.month + 1)
        return month.replace(year=y, month=m), None
    return None, None


def _expense_report(tid, site, period):
    months = _money_by_month(tid, site)
    start, end = _expense_period(period)
    keys = sorted(months)
    # every month from the first one with money to this month, so quiet months show too
    rows, running = [], Decimal(0)
    if keys:
        y, m = map(int, keys[0].split('-'))
        last = max(keys[-1], (datetime.utcnow() + _local_offset()).strftime('%Y-%m'))
        while f'{y:04d}-{m:02d}' <= last:
            k = f'{y:04d}-{m:02d}'
            r = months.get(k) or dict.fromkeys(_MONEY_KEYS, Decimal(0))
            out = r['spent'] + r['fees'] + r['sms'] + r['plan']
            running += r['sales'] - out
            rows.append(dict(r, month=k, label=datetime(y, m, 1).strftime('%b %Y'), out=out, net=r['sales'] - out, running=running))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    total = lambda rs, key: sum((r[key] for r in rs), Decimal(0))
    shown = [r for r in rows if (not start or r['month'] >= start.strftime('%Y-%m')) and (not end or r['month'] < end.strftime('%Y-%m'))]
    period_totals = {k: total(shown, k) for k in ('sales', 'fees', 'sms', 'plan', 'spent', 'out', 'net')}
    period_totals['safenet'] = period_totals['fees'] + period_totals['sms'] + period_totals['plan']
    # paid back: all time, whatever period is shown
    all_out, all_in = total(rows, 'out'), total(rows, 'sales')
    payback = {'invested': total(rows, 'spent'), 'out': all_out, 'in': all_in, 'net': all_in - all_out,
               'percent': min(100, int(all_in * 100 / all_out)) if all_out else (100 if all_in else 0)}
    if all_out and all_in >= all_out:
        for i, r in enumerate(rows):               # the month the running total last turned from loss to profit
            if r['running'] >= 0 and (i == 0 or rows[i - 1]['running'] < 0):
                payback['month'] = r['label']
    elif all_out:
        full = rows[-4:-1]                         # pace of the last three full months
        pace = total(full, 'net') / len(full) if full else Decimal(0)
        if pace > 0:
            payback['pace'] = pace
            payback['months_left'] = int(-(payback['net'] // pace))  # ceil of what is left / pace
    cats = {}
    q = scoped(Expense)
    q = q.filter(Expense.site_id == site.id) if site else q
    if start:
        q = q.filter(Expense.spent_on >= start)
    if end:
        q = q.filter(Expense.spent_on < end)
    items = q.order_by(Expense.spent_on.desc(), Expense.id.desc()).all()
    for e in items:
        cats[e.category] = cats.get(e.category, Decimal(0)) + Decimal(str(e.amount))
    names = dict(_expense_categories())
    by_cat = sorted(((names.get(k, k), v) for k, v in cats.items()), key=lambda x: -x[1])
    return {'rows': rows, 'shown': list(reversed(shown)), 'totals': period_totals, 'payback': payback,
            'items': items, 'by_cat': by_cat, 'by_kind': _expense_by_kind(items), 'start': start, 'end': end}


def _expense_by_kind(items):
    """[(key, name, total)] for one-time, recurring and maintenance, in that order (kinds with nothing left out)."""
    sums = {}
    for e in items:
        sums[e.kind or 'one_time'] = sums.get(e.kind or 'one_time', Decimal(0)) + Decimal(str(e.amount))
    return [(k, n, sums[k]) for k, n in _expense_kinds() if k in sums]


@app.route('/expenses')
@login_required
def expenses():
    if not _can_see_expenses():
        flash(tr("You don't have permission to open that page."), 'warning')
        return redirect(url_for('dashboard'))
    tid, site = tenant_id(), current_site()
    period = request.args.get('period', 'all')
    if period not in ('all', 'month', 'last_month', 'year', '12m'):
        period = 'all'
    report = _expense_report(tid, site, period)
    shared = None
    if site:                                       # costs shared by all sites are not in one site's numbers
        shared = Decimal(str(db.session.query(func.coalesce(func.sum(Expense.amount), 0))
                             .filter(Expense.tenant_id == tid, Expense.site_id.is_(None)).scalar()))
    return render_template('expenses/list.html', r=report, site=site, period=period, shared=shared,
                           categories=dict(_expense_categories()), can_edit=current_user.has_role('admin'),
                           kind_name=_expense_kind_name, kind_icons=EXPENSE_KIND_ICONS,
                           kind_badges={'one_time': 'text-bg-light', 'recurring': 'text-bg-info', 'maintenance': 'text-bg-warning'},
                           many_sites=len(tenant_sites()) > 1)


@app.route('/expenses.csv')
@login_required
def expenses_csv():
    if not _can_see_expenses():
        abort(403)
    site = current_site()
    _add_expense_repeats(tenant_id())
    q = scoped(Expense)
    q = q.filter(Expense.site_id == site.id) if site else q
    names = dict(_expense_categories())
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([tr('Date'), tr('Site'), tr('Type'), tr('Category'), tr('What'), tr('Paid to'), tr('Amount')])
    for e in q.order_by(Expense.spent_on, Expense.id):
        w.writerow([e.spent_on.isoformat(), e.site.name if e.site else tr('Whole business'), _expense_kind_name(e), names.get(e.category, e.category),
                    e.description, e.paid_to or '', f'{e.amount:.0f}'])
    name = re.sub(r'[^\w-]+', '-', (site.name if site else current_tenant().name)).strip('-').lower() or 'business'
    return Response(out.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename=expenses-{name}.csv'})


def _expense_from_form(e, f):
    """Fill an expense from the form. Returns a problem in words, or None."""
    try:
        amount = Decimal(re.sub(r'[,\s]', '', f.get('amount') or ''))
    except Exception:
        amount = None
    try:
        day = datetime.strptime(f.get('spent_on') or '', '%Y-%m-%d').date()
    except ValueError:
        return tr('Enter the date it was paid.')
    description = (f.get('description') or '').strip()[:200]
    site_id = f.get('site_id', type=int) or None
    category = f.get('category') or 'other'
    if amount is None or not amount.is_finite() or not 0 < amount < Decimal('10000000000'):
        return tr('Enter the amount paid, e.g. 150000.')
    if not description:
        return tr('Say what it was for, e.g. "2 access points".')
    if site_id and not any(x.id == site_id for x in tenant_sites()):
        return tr('Choose a site.')
    if day > (datetime.utcnow() + _local_offset()).date() + timedelta(days=1):
        return tr('The date cannot be in the future.')
    e.amount, e.spent_on, e.description, e.site_id = amount.quantize(Decimal('0.01')), day, description, site_id
    before = (e.kind, e.repeat_every, e.spent_on)
    kind = f.get('kind') or ('maintenance' if category in dict(_expense_maintenance()) else e.kind) or 'one_time'
    kind = kind if kind in dict(_expense_kinds()) else 'one_time'
    group = dict(_expense_maintenance() if kind == 'maintenance' else _expense_general())
    if category not in group:
        category = 'repairs' if kind == 'maintenance' else 'other'
    repeat_ends = None
    if kind == 'recurring' and not e.repeat_of_id and f.get('repeat_ends'):
        try:
            repeat_ends = datetime.strptime(f.get('repeat_ends'), '%Y-%m-%d').date()
        except ValueError:
            return tr('Enter the date of the last payment, or leave it empty.')
        if repeat_ends < day:
            return tr('The last payment cannot be before the first one.')
    e.kind, e.category = kind, category
    if kind == 'recurring' and not e.repeat_of_id and 'repeat_every' not in f:
        pass                                             # an older app: keeps how it repeats
    elif kind == 'recurring' and not e.repeat_of_id:     # the expense that repeats (the ones SafeNet added don't)
        repeat = f.get('repeat_every')
        e.repeat_every = repeat if repeat in dict(_expense_repeats()) else None
        e.repeat_ends = repeat_ends if e.repeat_every else None
    else:
        e.repeat_every, e.repeat_ends = None, None
    if (e.kind, e.repeat_every, e.spent_on) != before or (e.repeat_every and not e.repeat_next):
        _set_repeat_next(e)
    e.paid_to = (f.get('paid_to') or '').strip()[:100] or None
    return None


def _expense_page(e, title):
    return render_template('expenses/form.html', e=e, title=title, sites=tenant_sites(), general=_expense_general(),
                           maintenance=_expense_maintenance(), kinds=_expense_kinds(), repeats=_expense_repeats(),
                           currency=current_tenant().currency)


@app.route('/expenses/add', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def add_expense():
    site = current_site()
    e = Expense(tenant_id=tenant_id(), site_id=site.id if site else (tenant_sites()[0].id if len(tenant_sites()) == 1 else None),
                spent_on=(datetime.utcnow() + _local_offset()).date(), category=request.args.get('category') or 'equipment',
                kind=request.args.get('kind') if request.args.get('kind') in dict(_expense_kinds()) else 'one_time',
                repeat_every='month' if request.args.get('kind') == 'recurring' else None)
    if request.method == 'POST':
        _check_csrf()
        problem = _expense_from_form(e, request.form)
        if problem:
            flash(problem, 'danger')
        else:
            e.created_by_id = current_user.id
            db.session.add(e)
            db.session.commit()
            flash(tr('Expense saved: {amount}.', amount=f'{current_tenant().currency} {e.amount:,.0f}'), 'success')
            if request.form.get('again'):
                return redirect(url_for('add_expense', kind=e.kind, category=e.category))
            return redirect(url_for('expenses'))
    return _expense_page(e, tr('Add an expense'))


@app.route('/expenses/<int:expense_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin')
def edit_expense(expense_id):
    e = owned_or_404(Expense, expense_id)
    if request.method == 'POST':
        _check_csrf()
        problem = _expense_from_form(e, request.form)
        if problem:
            flash(problem, 'danger')
            db.session.rollback()
            e = owned_or_404(Expense, expense_id)
        else:
            db.session.commit()
            flash(tr('Expense saved: {amount}.', amount=f'{current_tenant().currency} {e.amount:,.0f}'), 'success')
            return redirect(url_for('expenses'))
    return _expense_page(e, tr('Change an expense'))


@app.route('/expenses/<int:expense_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_expense(expense_id):
    _check_csrf()
    e = owned_or_404(Expense, expense_id)
    _delete_expense(e)
    db.session.commit()
    flash(tr('Expense deleted.'), 'success')
    return redirect(url_for('expenses'))


def _delete_expense(e):
    """Delete an expense. The payments a recurring expense already added stay (they were paid); no more are added."""
    Expense.query.filter(Expense.repeat_of_id == e.id).update({'repeat_of_id': None}, synchronize_session=False)
    db.session.delete(e)


# ---------------------------------------------------------------------------
# Financial report: income statement for a period (on screen and as a PDF)
# ---------------------------------------------------------------------------
REPORT_PERIODS = ('this_month', 'last_month', 'this_quarter', 'last_quarter', 'this_year', 'last_year', '12m', 'all', 'custom')


def _report_period_names():
    return [('this_month', tr('This month')), ('last_month', tr('Last month')), ('this_quarter', tr('This quarter')),
            ('last_quarter', tr('Last quarter')), ('this_year', tr('This year')), ('last_year', tr('Last year')),
            ('12m', tr('Last 12 months')), ('all', tr('All time')), ('custom', tr('Choose months'))]


def _month_add(key, n):
    y, m = map(int, key.split('-'))
    y, m = divmod(y * 12 + m - 1 + n, 12)
    return f'{y:04d}-{m + 1:02d}'


def _report_months(period, first, last):
    """(first month, last month) as 'YYYY-MM' for a period; `first`/`last` are the custom choice."""
    now = (datetime.utcnow() + _local_offset()).strftime('%Y-%m')
    y, m = map(int, now.split('-'))
    q = f'{y:04d}-{(m - 1) // 3 * 3 + 1:02d}'
    return {'this_month': (now, now), 'last_month': (_month_add(now, -1),) * 2,
            'this_quarter': (q, now), 'last_quarter': (_month_add(q, -3), _month_add(q, -1)),
            'this_year': (f'{y}-01', now), 'last_year': (f'{y - 1}-01', f'{y - 1}-12'),
            '12m': (_month_add(now, -11), now)}.get(period) or (
        (first, last) if period == 'custom' else (None, now))


def _month_label(key):
    y, m = map(int, key.split('-'))
    return f"{tr(['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'][m - 1])} {y}"


def _finance_report(tid, site, period, first=None, last=None):
    """Everything the financial report shows, for one site (None = the whole business) and a run of months."""
    ok = lambda k: bool(k and re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', k))
    if period == 'custom' and not (ok(first) and ok(last)):
        period = 'this_month'
    start, end = _report_months(period, first, last)
    months = _money_by_month(tid, site)
    if start is None:                              # all time: from the first month with money
        start = min(months) if months else end
    if start > end:
        start, end = end, start
    zero = lambda: dict.fromkeys(_MONEY_KEYS, Decimal(0))

    def rows_for(data, a, b):
        out, k = [], a
        while k <= b:
            r = dict(data.get(k) or zero(), month=k, label=_month_label(k))
            r['safenet'] = r['fees'] + r['sms'] + r['plan']
            r['out'] = r['spent'] + r['safenet']
            r['net'] = r['sales'] - r['out']
            out.append(r)
            k = _month_add(k, 1)
        return out

    def sums(rows):
        t = {k: sum((r[k] for r in rows), Decimal(0)) for k in _MONEY_KEYS + ('safenet', 'out', 'net')}
        t['margin'] = round(float(t['net'] * 100 / t['sales']), 1) if t['sales'] else None
        return t

    rows = rows_for(months, start, end)
    running = Decimal(0)
    for r in rows:
        running += r['net']
        r['running'] = running
    totals = sums(rows)
    n = len(rows)
    prev = sums(rows_for(months, _month_add(start, -n), _month_add(start, -1)))
    change = lambda a, b: None if not b else round(float((a - b) * 100 / abs(b)))
    compare = {k: change(totals[k], prev[k]) for k in ('sales', 'out', 'net')}

    # the period in local dates, and in UTC for timestamps
    d0 = datetime.strptime(start + '-01', '%Y-%m-%d')
    d1 = datetime.strptime(_month_add(end, 1) + '-01', '%Y-%m-%d')
    u0, u1 = d0 - _local_offset(), d1 - _local_offset()
    q = scoped(Expense).filter(Expense.spent_on >= d0.date(), Expense.spent_on < d1.date())
    q = q.filter(Expense.site_id == site.id) if site else q
    items = q.order_by(Expense.spent_on, Expense.id).all()
    names = dict(_expense_categories())
    cats = {}
    for e in items:
        cats[e.category] = cats.get(e.category, Decimal(0)) + Decimal(str(e.amount))
    by_cat = sorted(((names.get(k, k), v) for k, v in cats.items()), key=lambda x: -x[1])

    view = _site_filters(tid, site)
    pkg = view['payments'](db.session.query(Payment.package_name, func.count(Payment.id), func.coalesce(func.sum(Payment.amount), 0))
                           .filter(Payment.tenant_id == tid, Payment.status == 'paid', Payment.paid_at >= u0, Payment.paid_at < u1)) \
        .group_by(Payment.package_name).all()
    packages = sorted(([name or tr('Other'), int(c), Decimal(str(a))] for name, c, a in pkg), key=lambda x: -x[2])
    cash = view['vouchers'](db.session.query(func.count(Voucher.id), func.coalesce(func.sum(Voucher.price), 0)).filter(
        Voucher.tenant_id == tid, Voucher.first_used_at >= u0, Voucher.first_used_at < u1, Voucher.price.isnot(None),
        or_(Voucher.batch.is_(None), Voucher.batch != 'online-payments'))).one()
    if cash[0]:
        packages.append([tr('Cash vouchers (sold by hand)'), int(cash[0]), Decimal(str(cash[1]))])

    sites = []
    if site is None and len(tenant_sites(tid)) > 1:
        for s in tenant_sites(tid):
            t = sums(rows_for(_money_by_month(tid, s), start, end))
            sites.append({'name': s.name, 'sales': t['sales'], 'out': t['out'], 'net': t['net'], 'margin': t['margin']})
        shared = scoped(Expense).filter(Expense.site_id.is_(None), Expense.spent_on >= d0.date(), Expense.spent_on < d1.date())
        shared = Decimal(str(shared.with_entities(func.coalesce(func.sum(Expense.amount), 0)).scalar())) + totals['plan']
        unlinked = totals['sales'] - sum((x['sales'] for x in sites), Decimal(0))
        other_out = totals['out'] - shared - sum((x['out'] for x in sites), Decimal(0))   # fees/SMS of sales without a site
        if shared or unlinked or other_out:
            sites.append({'name': tr('Shared and not linked to a site'), 'sales': unlinked, 'out': shared + other_out,
                          'net': unlinked - shared - other_out, 'margin': None, 'other': True})

    payback = _expense_report(tid, site, 'all')['payback']
    tenant = db.session.get(Tenant, tid)
    busy = [i for i, r in enumerate(rows) if any(r[k] for k in _MONEY_KEYS)]
    shown = rows[busy[0]:] if busy else rows[-1:]   # the months before the first money are left out of tables and charts
    return {'rows': rows, 'shown': shown, 'totals': totals, 'prev': prev, 'has_prev': bool(prev['sales'] or prev['out']), 'compare': compare, 'by_cat': by_cat, 'items': items,
            'packages': packages, 'sites': sites, 'payback': payback, 'period': period, 'start': start, 'end': end,
            'title': _month_label(start) if start == end else f'{_month_label(start)} – {_month_label(end)}',
            'site_name': site.name if site else (tr('All sites') if len(tenant_sites(tid)) > 1 else None),
            'all_sites': site is None and len(tenant_sites(tid)) > 1,
            'business': tenant.name, 'currency': tenant.currency, 'categories': names,
            'by_kind': _expense_by_kind(items), 'kind_of': {e.id: _expense_kind_name(e) for e in items},
            'generated': (datetime.utcnow() + _local_offset()).strftime('%d %b %Y, %H:%M'),
            'by': current_user.username if current_user.is_authenticated else ''}


def _report_args():
    period = request.args.get('period', 'this_month')
    return (period if period in REPORT_PERIODS else 'this_month'), request.args.get('from'), request.args.get('to')


@app.route('/reports/finance')
@login_required
def finance_report():
    if not _can_see_expenses():
        flash(tr("You don't have permission to open that page."), 'warning')
        return redirect(url_for('dashboard'))
    period, first, last = _report_args()
    rep = _finance_report(tenant_id(), current_site(), period, first, last)
    return render_template('reports/finance.html', rep=rep, periods=_report_period_names(),
                           pdf_url=url_for('finance_report_pdf', period=rep['period'], **({'from': rep['start'], 'to': rep['end']} if rep['period'] == 'custom' else {})))


@app.route('/reports/finance.pdf')
@login_required
def finance_report_pdf():
    if not _can_see_expenses():
        abort(403)
    return _finance_pdf_response()


def _finance_pdf_response():
    """The financial report PDF for the period in the query string (web page and mobile app)."""
    import finance_pdf
    period, first, last = _report_args()
    tenant = current_tenant()
    rep = _finance_report(tenant.id, current_site(), period, first, last)
    logo = None
    if tenant.portal_logo_type in ('image/png', 'image/jpeg', 'image/webp', 'image/gif'):
        logo = tenant.portal_logo
    pdf = finance_pdf.build(rep, tr, logo=logo, color=tenant.portal_color or '#051D60')
    name = re.sub(r'[^\w-]+', '-', f"{rep['business']} {rep['site_name'] or ''} {rep['start']} {rep['end'] if rep['end'] != rep['start'] else ''}").strip('-').lower()
    disposition = 'inline' if request.args.get('view') else 'attachment'
    return Response(pdf, mimetype='application/pdf', headers={'Content-Disposition': f'{disposition}; filename=financial-report-{name}.pdf'})


# ---------------------------------------------------------------------------
# Privacy policy and account deletion (public pages, needed for the app stores)
# ---------------------------------------------------------------------------
def _contact_email():
    return Config.MAIL_USERNAME or Config.ADMIN_EMAIL


@app.route('/privacy')
def privacy():
    return render_template('legal/privacy.html', **_privacy_values())


def _privacy_values():
    return dict(contact_email=_contact_email(), updated='11 November 2026', year=datetime.utcnow().year)


def _new_deletion_request(kind, account, contact=None, reason=None, source='web', admin=None, verified=False):
    req = DeletionRequest(kind=kind, account=account[:120], contact=(contact or '')[:120] or None, reason=(reason or '')[:500] or None,
                          source=source, verified=verified, admin_id=admin.id if admin else None,
                          tenant_id=admin.tenant_id if admin else None)
    db.session.add(req)
    db.session.commit()
    app.logger.info('account deletion requested: %s %s (%s)', kind, account, source)
    body = (f'Someone asked for their SafeNet account to be deleted.\n\nKind: {kind}\nAccount: {account}\n'
            f'Contact: {contact or "-"}\nFrom: {source}{" (signed in, so it is them)" if verified else " (check it is them)"}\n'
            f'Reason: {reason or "-"}\n\nHandle it in Platform: Deletions: {Config.PUBLIC_URL}/platform/deletions\n')
    for admin_ in Admin.query.filter_by(is_superadmin=True, is_active=True):
        if admin_.email:
            send_mail(admin_.email, f'Account deletion request: {account}', body)
    notify(None, 'platform', ('Account deletion request', f'{kind}: {account}'), people=_superadmins())
    db.session.commit()
    return req


@app.route('/delete-account', methods=['GET', 'POST'])
def delete_account():
    """Ask for a SafeNet account (a business login, or a Wi-Fi customer's phone number) and its data to be deleted."""
    sent = problem = None
    form = {'kind': request.form.get('kind', 'guest'), 'account': '', 'contact': '', 'reason': ''}
    if request.method == 'POST':
        _check_csrf()
        form.update({k: (request.form.get(k) or '').strip() for k in ('account', 'contact', 'reason')})
        ip = f'ip:{_client_ip()}'
        if form['kind'] not in ('business', 'guest'):
            form['kind'] = 'guest'
        if _rate_limited('delete', ip, 5, 60):
            problem = tr('Too many requests. Try again in an hour.')
        elif len(form['account']) < 3:
            problem = tr('Enter your username or email (business) or the phone number you buy Wi-Fi with.')
        elif form['kind'] == 'business' and not form['contact']:
            problem = tr('Enter a phone number or email we can reach you on.')
        else:
            _rate_hit('delete', ip)
            _new_deletion_request(form['kind'], form['account'], form['contact'] or form['account'], form['reason'])
            sent = True
    return render_template('legal/delete_account.html', sent=sent, problem=problem, form=form, contact_email=_contact_email(),
                           year=datetime.utcnow().year)


@app.route('/platform/deletions', methods=['GET', 'POST'])
@login_required
@superadmin_required
def platform_deletions():
    if request.method == 'POST':
        _check_csrf()
        req = db.get_or_404(DeletionRequest, request.form.get('id', type=int))
        status = request.form.get('status')
        if status in ('done', 'rejected', 'new'):
            req.status, req.note = status, (request.form.get('note') or '').strip()[:255] or req.note
            req.done_at = datetime.utcnow() if status != 'new' else None
            db.session.commit()
            flash(f'Request from {req.account} marked {status}.', 'success')
        return redirect(url_for('platform_deletions'))
    items = DeletionRequest.query.order_by(DeletionRequest.status != 'new', DeletionRequest.id.desc()).limit(200).all()
    return render_template('platform/deletions.html', items=items)


# ---------------------------------------------------------------------------
# Earnings, payment settings and withdrawals (phase 3)
# ---------------------------------------------------------------------------
@app.route('/earnings')
@login_required
def earnings():
    if not (current_user.has_role('admin') or (current_user.is_viewer and not current_user.site_id)):
        flash(tr("You don't have permission to open that page."), 'warning')
        return redirect(url_for('dashboard'))
    tenant = current_tenant()
    tid = tenant.id
    pf = _day_period()
    within = _earnings_in(tid, pf)
    paid = scoped(Payment).filter(Payment.status == 'paid')
    total = lambda col, q=paid: Decimal(str(q.with_entities(func.coalesce(func.sum(col), 0)).scalar()))
    platform_paid = paid.filter(Payment.provider_account == 'platform')
    balance, earned, withdrawn = tenant_balance(tid)
    stats = {
        'own_gross': total(Payment.amount, paid.filter(Payment.provider_account == 'own')),
        'platform_gross': total(Payment.amount, platform_paid),
        'fees': total(Payment.fee_amount, platform_paid),
        'earned': earned, 'withdrawn': withdrawn, 'balance': withdrawable(tid), 'deposits': unspent_deposits(tid),
        'sms_count': sms_totals(tid)[0], 'sms_balance': Decimal(str(db.session.query(func.coalesce(func.sum(SmsCharge.amount), 0))
                                                                    .filter(SmsCharge.tenant_id == tid, SmsCharge.method == 'balance').scalar())),
        'sms_month': sms_totals(tid, _month_start()),
        'plan_balance': plan_from_balance(tid),
    }
    most = 500 if pf['on'] else 50                 # a chosen period is listed in full, as far as a page can
    withdrawals = scoped(Withdrawal).filter(*_within(pf, Withdrawal.created_at)).order_by(Withdrawal.created_at.desc()).limit(most).all()
    plan_paid = scoped(SubscriptionPayment).filter(SubscriptionPayment.balance_amount > 0,
                                                   SubscriptionPayment.status.in_(('pending', 'paid', 'review')),
                                                   *_within(pf, SubscriptionPayment.created_at)) \
        .order_by(SubscriptionPayment.id.desc()).limit(most).all()
    sms_history = SmsCharge.query.filter_by(tenant_id=tid).filter(*_within(pf, SmsCharge.created_at)) \
        .order_by(SmsCharge.id.desc()).limit(max(most, 100)).all()
    form = WithdrawalForm(phone=tenant.phone or '')
    if not Config.CLICKPESA_PAYOUTS:            # Lipa Namba is paid through ClickPesa only (switch in Platform: Billing)
        form.method.choices = [c for c in form.method.choices if c[0] != 'lipa']
    snippe_fee = _withdraw_fee('mobile') or _withdraw_fee('bank')
    return render_template('earnings.html', stats=stats, pf=pf, within=within, withdrawals=withdrawals, plan_paid=plan_paid, form=form,
                           withdraw_fee=snippe_fee, fee_methods=[m for m in ('mobile', 'bank') if _via_snippe(m)],
                           fee_percent=_fee_percent(tenant), min_withdrawal=_min_withdrawal(), sms_price=Config.SMS_PRICE,
                           sms_history=sms_history,
                           can_withdraw=current_user.has_role('owner'))


@app.route('/earnings/withdraw', methods=['POST'])
@login_required
@role_required('owner')
def request_withdrawal():
    form = WithdrawalForm()
    if not form.validate_on_submit():
        flash(' '.join(str(e) for errs in form.errors.values() for e in errs) or tr('Check the form.'), 'danger')
        return redirect(url_for('earnings'))
    phone = _normalize_tz_phone(form.phone.data)
    if not phone:
        flash(tr('Enter a valid mobile number, e.g. 0712 345 678.'), 'danger')
        return redirect(url_for('earnings'))
    method = form.method.data if form.method.data in ('mobile', 'lipa', 'bank') else 'mobile'
    if method == 'lipa' and not Config.CLICKPESA_PAYOUTS:
        flash(tr("Withdrawing to a Lipa Namba isn't available right now. Choose mobile money or a bank."), 'danger')
        return redirect(url_for('earnings'))
    account_name = (form.account_name.data or '').strip() or None
    lipa_namba = re.sub(r'\D', '', form.lipa_namba.data or '')
    bank_name, bank_account = (form.bank_name.data or '').strip(), (form.bank_account.data or '').strip()
    problem = None
    if method == 'lipa' and not re.fullmatch(r'\d{5,12}', lipa_namba):
        problem = tr('Enter the Lipa Namba (the merchant till number, digits only).')
    elif method == 'lipa' and not form.lipa_network.data:
        problem = tr('Choose the network or bank of the Lipa Namba.')
    elif method == 'bank' and not (bank_name and bank_account and account_name):
        problem = tr('Enter the bank, the account number and the name on the account.')
    if problem:
        flash(problem, 'danger')
        return redirect(url_for('earnings'))
    tenant = Tenant.query.filter_by(id=tenant_id()).with_for_update().populate_existing().one()   # one request at a time
    amount = Decimal(str(form.amount.data))
    balance = withdrawable(tenant.id)
    least = _min_withdrawal(method)
    if amount < least:
        db.session.rollback()
        flash(tr('The minimum withdrawal is {cur} {amount}.', cur=tenant.currency, amount=f'{least:,}'), 'danger')
        return redirect(url_for('earnings'))
    fee = _withdraw_fee(method)
    if amount + (fee or 0) > balance:
        db.session.rollback()
        if fee:
            flash(tr('You can withdraw up to {cur} {amount} (your balance less the {fee} withdrawal fee).', cur=tenant.currency,
                     amount=f'{max(balance - fee, 0):,.0f}', fee=f'{fee:,.0f}'), 'danger')
        else:
            flash(tr('You can withdraw up to {cur} {amount}.', cur=tenant.currency, amount=f'{balance:,.0f}'), 'danger')
        return redirect(url_for('earnings'))
    # the owner's password, then a code by SMS to the business phone (which only the platform admin can change)
    if _rate_limited('wdpass', f'admin:{current_user.id}', 5, 15):
        db.session.rollback()
        flash(tr('Too many wrong passwords. Please wait a few minutes and try again.'), 'danger')
        return redirect(url_for('earnings'))
    if not current_user.check_password(request.form.get('password') or ''):
        _rate_hit('wdpass', f'admin:{current_user.id}')
        db.session.commit()
        flash(tr('Your password is not right.'), 'danger')
        return redirect(url_for('earnings'))
    w = Withdrawal(tenant_id=tenant.id, amount=amount + (fee or 0), phone=phone, account_name=account_name, method=method,
                   requested_by_id=current_user.id, fee_charged=fee)      # the fee on top: `amount` is what reaches them
    if method == 'lipa':
        w.lipa_namba, w.lipa_network = lipa_namba, form.lipa_network.data
    elif method == 'bank':
        w.bank_name, w.bank_account = bank_name[:80], bank_account[:40]
    code_phone = _normalize_tz_phone(tenant.phone or '')
    if current_user.is_superadmin and not (code_phone and sms_is_configured()):
        # the platform admin withdrawing for a business: only with the code from the business's own phone
        db.session.rollback()
        flash("The business must confirm with a code by SMS to its phone, and it has no phone (or SMS isn't set up).", 'danger')
        return redirect(url_for('earnings'))
    if code_phone and sms_is_configured():
        w.status = 'verifying'
        db.session.add(w)
        db.session.flush()
        _send_withdrawal_code(w, code_phone)
        db.session.commit()
        return redirect(url_for('confirm_withdrawal', wid=w.id))
    db.session.add(w)                  # no business phone (or no SMS): the platform admin checks and pays it
    db.session.commit()
    notify(None, 'platform', (f'Withdrawal to pay: {tenant.name}', f'{tenant.currency} {amount:,.0f} to {w.destination}'), people=_superadmins())
    db.session.commit()
    for admin in Admin.query.filter_by(is_superadmin=True, is_active=True):
        send_mail(admin.email, f'Withdrawal request: {tenant.name} {tenant.currency} {amount:,.0f}',
                  f'{tenant.name} asked to withdraw {tenant.currency} {amount:,.0f} to {w.destination}'
                  f'{" (" + w.account_name + ")" if w.account_name else ""}.\n\nProcess it at {_link("platform_payouts")}\n')
    flash(tr('Withdrawal of {cur} {amount} requested. You will get an email when it is paid.', cur=tenant.currency,
             amount=f'{amount:,.0f}'), 'success')
    return redirect(url_for('earnings'))


WITHDRAWAL_CODE_MINUTES = 10


def _withdrawal_code_hash(w, code):
    return hmac.new(Config.SECRET_KEY.encode(), f'withdrawal:{w.id}:{code}'.encode(), hashlib.sha256).hexdigest()


def _send_withdrawal_code(w, phone):
    """A new 6-digit code by SMS for this withdrawal. Caller commits."""
    code = f'{secrets.randbelow(10 ** 6):06d}'
    w.otp_hash, w.otp_tries = _withdrawal_code_hash(w, code), 0
    w.otp_expires_at = datetime.utcnow() + timedelta(minutes=WITHDRAWAL_CODE_MINUTES)
    w.otp_sends = (w.otp_sends or 0) + 1
    if w.requested_by and w.requested_by.is_superadmin:      # SafeNet support withdrawing for the business
        send_sms_async(phone, f'SafeNet: SafeNet support is withdrawing {w.tenant.currency} {w.sent_amount:,.0f} to {w.destination} '
                              f'for you. Code: {code}. Give it to SafeNet support only if you asked them to. '
                              f'It expires in {WITHDRAWAL_CODE_MINUTES} minutes.')
        return
    send_sms_async(phone, f'SafeNet: your code to withdraw {w.tenant.currency} {w.sent_amount:,.0f} to {w.destination} is {code}. '
                          f'It expires in {WITHDRAWAL_CODE_MINUTES} minutes. Never share it with anyone.')


@app.route('/earnings/withdraw/<int:wid>/confirm', methods=['GET', 'POST'])
@login_required
@role_required('owner')
def confirm_withdrawal(wid):
    """The code sent to the business phone: then the payout goes out straight away (no platform admin needed)."""
    w = Withdrawal.query.filter_by(id=wid, tenant_id=tenant_id()).first_or_404()
    if w.status != 'verifying':
        return redirect(url_for('earnings'))
    phone = _normalize_tz_phone(w.tenant.phone or '')
    if request.method == 'POST':
        _check_csrf()
        if request.form.get('action') == 'resend':
            if (w.otp_sends or 0) >= 3:
                flash(tr('No more codes for this withdrawal. Start again.'), 'danger')
            elif phone:
                _send_withdrawal_code(w, phone)
                flash(tr('A new code was sent.'), 'info')
            db.session.commit()
            return redirect(url_for('confirm_withdrawal', wid=w.id))
        if request.form.get('action') == 'cancel':
            w.status, w.note, w.otp_hash = 'rejected', 'Cancelled before the code was entered', None
            db.session.commit()
            flash(tr('Withdrawal cancelled.'), 'info')
            return redirect(url_for('earnings'))
        code = re.sub(r'\D', '', request.form.get('code') or '')
        if not w.otp_hash or w.otp_expires_at < datetime.utcnow():
            flash(tr('The code has expired. Ask for a new one.'), 'danger')
            return redirect(url_for('confirm_withdrawal', wid=w.id))
        if (w.otp_tries or 0) >= 5:
            flash(tr('Too many wrong codes. Ask for a new one.'), 'danger')
            return redirect(url_for('confirm_withdrawal', wid=w.id))
        if not hmac.compare_digest(w.otp_hash, _withdrawal_code_hash(w, code)):
            w.otp_tries = (w.otp_tries or 0) + 1
            db.session.commit()
            flash(tr('That code is not right.'), 'danger')
            return redirect(url_for('confirm_withdrawal', wid=w.id))
        # the code is right: check the balance again (one at a time), then pay
        tenant = Tenant.query.filter_by(id=w.tenant_id).with_for_update().populate_existing().one()
        w = Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().one()
        balance = withdrawable(tenant.id)
        if w.amount > balance:
            w.status, w.note, w.otp_hash = 'rejected', 'More than the balance', None
            db.session.commit()
            flash(tr('You can withdraw up to {cur} {amount}.', cur=tenant.currency, amount=f'{balance:,.0f}'), 'danger')
            return redirect(url_for('earnings'))
        w.status, w.otp_hash = 'requested', None
        db.session.commit()
        options = _payout_options(w)
        w = Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().one()
        error = _send_payout_now(w, options[0]) if options else 'No payout service is set up for this kind of withdrawal.'
        if error:
            log.warning('withdrawal %s left for the platform admin: %s', wid, error)
            notify(None, 'platform', (f'Withdrawal to pay by hand: {tenant.name}', f'{tenant.currency} {w.amount:,.0f} to {w.destination}: {error}'[:300]),
                   people=_superadmins())
            notify(tenant.id, 'withdrawal', {
                'en': (f'Withdrawal delayed: {tenant.currency} {w.amount:,.0f}', f'It could not go out automatically, so SafeNet will send it to {w.destination} by hand.'),
                'sw': (f'Utoaji umechelewa: {tenant.currency} {w.amount:,.0f}', f'Haukuweza kutumwa wenyewe, hivyo SafeNet itatuma kwa {w.destination} kwa mkono.')},
                   link='earnings')
            db.session.commit()
            for admin in Admin.query.filter_by(is_superadmin=True, is_active=True):
                send_mail(admin.email, f'Withdrawal to pay by hand: {tenant.name} {tenant.currency} {w.amount:,.0f}',
                          f'{tenant.name} confirmed a withdrawal of {tenant.currency} {w.amount:,.0f} to {w.destination} with the '
                          f'code sent to its phone, but it could not be sent automatically: {error}\n\n'
                          f'Send it at {_link("platform_payouts")}\n')
            flash(tr('Confirmed. SafeNet will send {cur} {amount} to {dest} shortly.', cur=tenant.currency,
                     amount=f'{w.amount:,.0f}', dest=w.destination), 'success')
        else:
            flash(tr('{cur} {amount} is on its way to {dest}.', cur=tenant.currency, amount=f'{w.amount:,.0f}', dest=w.destination), 'success')
        return redirect(url_for('earnings'))
    masked = f'0{phone[3:6]} ••• {phone[-3:]}' if phone else ''
    return render_template('withdraw_confirm.html', w=w, masked=masked, minutes=WITHDRAWAL_CODE_MINUTES,
                           can_resend=(w.otp_sends or 0) < 3, for_business=current_user.is_superadmin)


@app.route('/settings/payments', methods=['GET', 'POST'])
@login_required
@role_required('owner')
def payment_settings():
    tenant = current_tenant()
    form = PaymentSettingsForm(payment_mode=tenant.payment_mode, client_id=tenant.clickpesa_client_id,
                               own_provider=tenant.own_provider or 'snippe')
    if form.validate_on_submit():
        mode = form.payment_mode.data
        tenant.own_provider = form.own_provider.data if form.own_provider.data in paylib.PROVIDERS else 'clickpesa'
        if form.client_id.data is not None:
            tenant.clickpesa_client_id = form.client_id.data.strip() or None
        if form.api_key.data:
            tenant.clickpesa_api_key_enc = secretbox.encrypt(form.api_key.data.strip())
        if form.checksum_key.data:
            tenant.clickpesa_checksum_key_enc = secretbox.encrypt(form.checksum_key.data.strip())
        if form.clear_checksum.data:
            tenant.clickpesa_checksum_key_enc = None
        if form.snippe_api_key.data:
            tenant.snippe_api_key_enc = secretbox.encrypt(form.snippe_api_key.data.strip())
        if form.snippe_webhook_key.data:
            tenant.snippe_webhook_key_enc = secretbox.encrypt(form.snippe_webhook_key.data.strip())
        own = _own_account(tenant)
        if mode == 'own' and not paylib.is_ready(own):
            db.session.rollback()
            flash(tr('Enter your Snippe API key to receive payments directly.') if own.provider == 'snippe' else
                  tr('Enter your ClickPesa Client ID and API key to receive payments directly.'), 'danger')
            return redirect(url_for('payment_settings'))
        if mode == 'own' and own.provider == 'snippe' and not own.creds.webhook_key:
            flash(tr('Saved. Add your Snippe webhook signing key too, so payments are confirmed the moment they arrive.'), 'warning')
        tenant.payment_mode = mode
        db.session.commit()
        flash(tr('Payment settings saved.'), 'success')
        return redirect(url_for('payment_settings'))
    platform = _platform_account()
    return render_template('payment_settings.html', form=form, has_api_key=bool(tenant.clickpesa_api_key_enc),
                           has_checksum=bool(tenant.clickpesa_checksum_key_enc), fee_percent=_fee_percent(tenant),
                           has_snippe_key=bool(tenant.snippe_api_key_enc), has_snippe_webhook=bool(tenant.snippe_webhook_key_enc),
                           webhook_url=_link('clickpesa_webhook'), snippe_webhook_url=_link('snippe_webhook'),
                           platform_ready=paylib.is_ready(platform), platform_name=paylib.name(platform),
                           sms_price=Config.SMS_PRICE, sms_month=sms_totals(tenant.id, _month_start()),
                           sms_ready=sms_is_configured(), tenant=tenant, owner_phone=_owner_phone(tenant), summary_hour=SUMMARY_HOUR)


@app.route('/settings/sms', methods=['POST'])
@login_required
@role_required('owner')
def sms_setting():
    """Switch voucher SMS to guests on or off (on its own, so nothing else on the page can stop it saving)."""
    _check_csrf()
    tenant = current_tenant()
    on = request.form.get('sms') == 'on'
    if tenant.sms_to_guests != on:
        tenant.sms_to_guests, tenant.sms_changed_at = on, datetime.utcnow()
        db.session.commit()
        log.info('tenant %s turned voucher SMS %s', tenant.id, 'on' if on else 'off')
    flash(tr('Voucher SMS to guests is ON: each SMS costs TZS {price}.', price=Config.SMS_PRICE) if on else
          tr('Voucher SMS to guests is OFF: no SMS are sent or charged.'), 'success')
    return redirect(url_for('payment_settings') + '#sms')


@app.route('/settings/notifications', methods=['POST'])
@login_required
@role_required('owner')
def notification_settings():
    """Sale alerts and the daily summary for the owner."""
    _check_csrf()
    tenant = current_tenant()
    raw = (request.form.get('notify_phone') or '').strip()
    phone = _normalize_tz_phone(raw) if raw else None
    if raw and not phone:
        flash(tr('Enter a valid mobile number for alerts, e.g. 0712 345 678.'), 'danger')
        return redirect(url_for('payment_settings') + '#alerts')
    tenant.notify_phone = phone
    tenant.notify_sale_sms = bool(request.form.get('sale_sms'))
    tenant.notify_daily_sms = bool(request.form.get('daily_sms'))
    tenant.notify_daily_email = bool(request.form.get('daily_email'))
    if (tenant.notify_sale_sms or tenant.notify_daily_sms) and not _owner_phone(tenant):
        db.session.rollback()
        flash(tr('Add the mobile number the alerts should go to.'), 'danger')
        return redirect(url_for('payment_settings') + '#alerts')
    db.session.commit()
    flash(tr('Alerts saved.'), 'success')
    return redirect(url_for('payment_settings') + '#alerts')


@app.route('/settings/payments/test', methods=['POST'])
@login_required
@role_required('owner')
def test_payment_settings():
    _check_csrf()
    account = _own_account(current_tenant())
    label = paylib.name(account)
    if not paylib.is_ready(account):
        flash(tr('Save your {provider} keys first.', provider=label), 'warning')
    else:
        try:
            paylib.test(account)
            flash(tr('{provider} accepted your keys.', provider=label), 'success')
        except paylib.PaymentError as e:
            flash(tr('{provider} rejected the keys: {error}', provider=label, error=e), 'danger')
    return redirect(url_for('payment_settings'))


def _payouts_ready(provider=None):
    """Can SafeNet send payouts itself through this provider (or through any)?"""
    ready = {'clickpesa': bool(Config.CLICKPESA_PAYOUTS) and clickpesa.is_configured(clickpesa.platform_credentials()),
             'snippe': snippe.is_configured(_platform_snippe_creds())}
    return ready.get(provider, False) if provider else ready


SNIPPE_PAYOUT_MIN = 5000          # the least Snippe sends in one payout (after its fee comes off)
_snippe_fee_cache = {}


def _snippe_payout_fee(amount=SNIPPE_PAYOUT_MIN):
    """Snippe's fee for a payout of `amount` (a flat 1,500 so far), asked at most hourly; None when it can't be asked."""
    hit = _snippe_fee_cache.get(int(amount))
    if hit and time.time() - hit[1] < 3600:
        return hit[0]
    try:
        fee = Decimal(math.ceil(Decimal(str((snippe.payout_fee(amount, _platform_snippe_creds()) or {}).get('fee_amount')))))
    except Exception:
        return hit[0] if hit else None
    _snippe_fee_cache[int(amount)] = (fee, time.time())
    return fee


def _via_snippe(method):
    """Withdrawals of this kind go out through Snippe (mobile money and banks; Lipa Namba is ClickPesa's)."""
    return method in ('mobile', 'bank') and _payouts_ready('snippe')


def _withdraw_fee(method):
    """Snippe's payout fee (a flat 1,500 for any amount), added on top of what the business withdraws and taken from its
    balance with it: withdraw 5,000, receive 5,000, 6,500 comes off. None when it isn't sent through Snippe (then the
    provider's fee comes off the amount, as before)."""
    if not _via_snippe(method):
        return None
    fee = _snippe_payout_fee()
    return fee if fee is not None else Decimal(1500)


def _min_withdrawal(method='mobile'):
    """The least a business can withdraw (what it receives): the platform's minimum, and Snippe's own 5,000."""
    least = Config.MIN_WITHDRAWAL
    if _via_snippe(method):
        least = max(least, SNIPPE_PAYOUT_MIN)
    return int(least)


def _payout_options(w):
    """Providers that can pay this withdrawal, the default first: Snippe for mobile money and banks,
    ClickPesa for Lipa Namba (Snippe can't) and as the other choice for mobile money."""
    ready = _payouts_ready()
    wanted = {'lipa': ['clickpesa'], 'bank': ['snippe'], 'mobile': ['snippe', 'clickpesa']}.get(w.method, [])
    return [p for p in wanted if ready[p]]


def _finish_withdrawal(w, status, reference=None, note=None):
    """Mark a withdrawal paid or rejected and tell the tenant (email + SMS). Caller commits."""
    w.status = status
    if reference:
        w.reference = reference
    w.note = note or None
    w.processed_at = datetime.utcnow()
    if current_user and getattr(current_user, 'is_authenticated', False):
        w.processed_by_id = current_user.id
    owner = Admin.query.filter_by(tenant_id=w.tenant_id, role='owner').first()
    amount = f'{w.tenant.currency} {w.amount:,.0f}'
    sent = f'{w.tenant.currency} {w.sent_amount:,.0f}' + (f' ({amount} less the {w.fee_charged:,.0f} payout fee)' if w.fee_charged else '')
    if owner:
        body = (f'Your withdrawal of {amount} to {w.destination} was sent: {sent}. Reference: {w.reference}.\n'
                if status == 'paid' else
                f'Your withdrawal of {amount} was not approved{": " + note if note else ""}. '
                f'The amount is back in your balance.\n')
        send_mail(owner.email, f'Withdrawal {status}', body)
    cur = w.tenant.currency
    if status == 'paid':
        fee = f' (fee {w.fee_charged:,.0f})' if w.fee_charged else ''
        fee_sw = f' (ada {w.fee_charged:,.0f})' if w.fee_charged else ''
        notify(w.tenant_id, 'withdrawal', {'en': (f'Withdrawal sent: {cur} {w.sent_amount:,.0f}', f'Sent to {w.destination}{fee}. Ref {w.reference}.'),
                                           'sw': (f'Pesa imetumwa: {cur} {w.sent_amount:,.0f}', f'Imetumwa kwa {w.destination}{fee_sw}. Kumb. {w.reference}.')},
               link='earnings')
    else:
        why = f': {note}' if note else ''
        notify(w.tenant_id, 'withdrawal', {'en': ('Withdrawal not approved', f'{amount}{why}. It is back in your balance.'),
                                           'sw': ('Utoaji haukuidhinishwa', f'{amount}{why}. Imerudi kwenye salio lako.')},
               link='earnings')
    if status == 'paid':
        send_sms_async(w.phone, f'SafeNet: {w.tenant.currency} {w.sent_amount:,.0f} has been sent to {"this number" if w.method == "mobile" else w.destination}'
                                f'{f" (fee {w.fee_charged:,.0f})" if w.fee_charged else ""}. Ref {w.reference}.')
    else:
        send_sms_async(_normalize_tz_phone(w.tenant.phone or '') or w.phone, f'SafeNet: your withdrawal of {amount} '
                       f'was not approved{": " + note if note else ""}. It is back in your balance.')


# When a provider doesn't answer a payout request, the money may have left. The withdrawal then stays 'sending' (so nobody
# can send it again, pay it by hand or reject it) and the payout is looked up by our reference: after 2 minutes (the request
# itself is over by then), and only when the provider still doesn't have it after 15 is it taken as never sent.
PAYOUT_LOOKUP_MINUTES, PAYOUT_LOST_MINUTES = 2, 15


def _payout_refused(error):
    """The provider clearly said no, so nothing was sent. Anything else (no answer, its own error, a reference it
    already has) leaves open whether the money left."""
    return bool(re.match(r'4\d\d\b', str(error))) and not str(error).startswith(('408', '409')) and 'already used' not in str(error)


def _snippe_payout_by_ref(ref, since):
    """(the payout at Snippe with our reference or None, whether its whole list since then was read)"""
    items, complete = snippe.list_payouts(_platform_snippe_creds(), (since - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S'))
    return next((x for x in items if str((x.get('metadata') or {}).get('order_reference') or '') == ref), None), complete


def _find_unclear_payout(w):
    """Look up a payout whose answer was lost. True once the provider's record is tied to the withdrawal. Caller commits."""
    started = w.payout_started_at or w.created_at
    age = datetime.utcnow() - started
    if age < timedelta(minutes=PAYOUT_LOOKUP_MINUTES):
        return False
    try:
        if w.payout_provider == 'snippe':
            tx, complete = _snippe_payout_by_ref(w.payout_ref, started)
        else:
            tx, complete = clickpesa.query_payout(w.payout_ref), True
    except (clickpesa.ClickPesaError, snippe.SnippeError) as e:
        log.warning('looking for payout %s failed: %s', w.payout_ref, e)
        return False
    if tx:
        if w.payout_provider == 'snippe':
            w.payout_id = str(tx.get('reference') or '')[:64] or None
            w.payout_fee = Decimal(str(((tx.get('fees') or {}).get('value')) or 0))
        else:
            w.payout_fee = Decimal(str(tx.get('fee') or 0))
        w.payout_status, w.payout_error = str(tx.get('status') or 'pending').upper()[:16], None
        log.info('payout %s found after a lost answer', w.payout_ref)
        return True
    if complete and age >= timedelta(minutes=PAYOUT_LOST_MINUTES):
        name = paylib.PROVIDERS.get(w.payout_provider or 'clickpesa')
        w.status, w.payout_error, w.payout_ref = 'requested', f'{name} did not get the request, so nothing was sent. Send it again.', None
        notify(None, 'platform', (f'Withdrawal to send again: {w.tenant.name}', f'{w.tenant.currency} {w.amount:,.0f}: {w.payout_error}'),
               people=_superadmins())
        for admin in _superadmins():
            send_mail(admin.email, f'Withdrawal to send again: {w.tenant.name} {w.tenant.currency} {w.amount:,.0f}',
                      f'{w.payout_error}\n\n{_link("platform_payouts")}\n')
    return False


def _settle_unclear_payouts():
    """Every minute: the payouts whose answer was lost."""
    for wid in [w.id for w in Withdrawal.query.filter_by(status='sending').limit(50) if w.payout_unclear]:
        _refresh_withdrawal(Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().one())
        db.session.commit()


def _refresh_withdrawal(w):
    """Ask the provider how a payout that is being sent is doing. Caller commits."""
    if w.status != 'sending' or not w.payout_ref:
        return
    if w.payout_unclear and not _find_unclear_payout(w):
        return
    try:
        if w.payout_provider == 'snippe':
            data = snippe.get_payout(w.payout_id, _platform_snippe_creds()) if w.payout_id else None
            status = str((data or {}).get('status') or '').lower()
            done, failed = status in snippe.PAYOUT_DONE, status in snippe.PAYOUT_FAILED
            reason = (data or {}).get('failure_reason') or status
            settled_ref = w.payout_id
        else:
            data = clickpesa.query_payout(w.payout_ref)
            status = str((data or {}).get('status') or '')
            done, failed = status in clickpesa.PAYOUT_DONE, status in clickpesa.PAYOUT_FAILED
            reason = status.lower()
            settled_ref = str((data or {}).get('id') or w.payout_ref)
    except (clickpesa.ClickPesaError, snippe.SnippeError) as e:
        log.warning('payout %s check failed: %s', w.payout_ref, e)
        return
    if data is None:
        return
    name = paylib.PROVIDERS.get(w.payout_provider or 'clickpesa')
    w.payout_status = status.upper()[:16]
    if done:
        _finish_withdrawal(w, 'paid', reference=settled_ref[:64], note=w.note)
        log.info('payout %s settled', w.payout_ref)
    elif failed:
        # back in the queue: the platform admin can retry or pay by hand
        log.warning('payout %s %s', w.payout_ref, status)
        w.status, w.payout_error = 'requested', f'{name}: payout {reason}'[:255]
        w.payout_ref = w.payout_id = None


def _lipa_provider_code(providers, network, chosen=None):
    """The ClickPesa providerCode for a Lipa Namba: the admin's pick, else the one matching the tenant's network."""
    codes = {code for _, code in providers}
    if chosen in codes:
        return chosen
    want = re.sub(r'[^a-z]', '', (network or '').lower().replace('vodacom', '').replace('mixxbyyas', 'yas'))
    for name, code in providers:
        have = re.sub(r'[^a-z]', '', name.lower())
        if want and (want in have or have in want):
            return code
    return None


@app.route('/platform/payouts')
@login_required
@superadmin_required
def platform_payouts():
    status = request.args.get('status', 'requested')
    for wid in [w.id for w in Withdrawal.query.filter_by(status='sending').limit(20)]:     # settle payouts in flight
        _refresh_withdrawal(Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().one())
    db.session.commit()
    query = Withdrawal.query
    if status == 'requested':
        query = query.filter(Withdrawal.status.in_(('requested', 'sending')))
    elif status:
        query = query.filter_by(status=status)
    items = query.order_by(Withdrawal.created_at.desc()).limit(200).all()
    fees = db.session.query(func.coalesce(func.sum(Payment.fee_amount), 0)).filter(
        Payment.status == 'paid', Payment.provider_account == 'platform').scalar()
    owed = {t.id: tenant_balance(t.id)[0] for t in Tenant.query.all()}
    return render_template('platform/payouts.html', withdrawals=items, status=status, fees=fees,
                           owed=owed, tenants=Tenant.query.all(), payouts_ready=any(_payouts_ready().values()),
                           options={w.id: _payout_options(w) for w in items if w.status == 'requested'},
                           provider_names=paylib.PROVIDERS)


# ---------------------------------------------------------------------------
# The platform admin's own earnings: SafeNet's fee on guest payments, SMS charged to businesses' balances and
# subscriptions, less what they cost and what was already taken out; withdrawn through Snippe with the password and
# a code by SMS to PLATFORM_PHONE (set in .env on the server, so a stolen login can't send the code elsewhere).
# ---------------------------------------------------------------------------
def _platform_profit(pf=None):
    """SafeNet's own earnings, all time or within a _day_period ('available' only means something for all time)."""
    total = lambda q, col: Decimal(str(q.with_entities(func.coalesce(func.sum(col), 0)).scalar()))
    paid_platform = Payment.query.filter(Payment.status == 'paid', Payment.provider_account == 'platform',
                                         *_within(pf, _paid_or_made()))
    subs = SubscriptionPayment.query.filter(SubscriptionPayment.status == 'paid',
                                            SubscriptionPayment.method.in_(tuple(paylib.PROVIDERS) + ('balance',)),
                                            *_within(pf, func.coalesce(SubscriptionPayment.paid_at, SubscriptionPayment.created_at)))
    agent_sent = AgentWithdrawal.query.filter(AgentWithdrawal.status.in_(('paid', 'sending')), *_within(pf, AgentWithdrawal.created_at))
    snippe_subs = total(subs.filter(SubscriptionPayment.method == 'snippe'),
                        SubscriptionPayment.amount - SubscriptionPayment.balance_amount + SubscriptionPayment.fee_amount)
    sent = Withdrawal.query.filter(Withdrawal.status.in_(('paid', 'sending')), *_within(pf, Withdrawal.created_at))
    taken = PlatformWithdrawal.query.filter(PlatformWithdrawal.status.in_(('sending', 'paid')),
                                            *_within(pf, PlatformWithdrawal.created_at))
    p = dict(fees=total(paid_platform, Payment.fee_amount),
             sms=total(SmsCharge.query.filter(SmsCharge.method == 'balance', *_within(pf, SmsCharge.created_at)), SmsCharge.amount),
             # with the mobile-money fee the business paid on top (since 2026-11; before, SafeNet bore Snippe's share)
             subs=total(subs, SubscriptionPayment.amount + SubscriptionPayment.fee_amount),
             subs_fees=Decimal(math.ceil(snippe_subs * Decimal(str(Config.SNIPPE_FEE_PERCENT)) / 100)),
             # what the providers charged for payouts, less what businesses paid of it (taken from what they received)
             payout_fees=total(sent, Withdrawal.payout_fee) - total(sent, Withdrawal.fee_charged)
                         + total(agent_sent, AgentWithdrawal.payout_fee) - total(agent_sent, AgentWithdrawal.fee_charged),
             agents=total(subs, SubscriptionPayment.agent_amount),        # the agents' profit inside subs: never SafeNet's
             taken=total(taken, PlatformWithdrawal.amount) + total(taken, PlatformWithdrawal.payout_fee))
    p['earned'] = p['fees'] + p['sms'] + p['subs'] - p['agents'] - p['subs_fees'] - p['payout_fees']
    p['available'] = p['earned'] - p['taken']
    return p


PLATFORM_CODE_MINUTES = 10


def _platform_code_hash(pw, code):
    return hmac.new(Config.SECRET_KEY.encode(), f'platform-withdrawal:{pw.id}:{code}'.encode(), hashlib.sha256).hexdigest()


def _send_platform_code(pw):
    """A new 6-digit code by SMS to PLATFORM_PHONE. Caller commits."""
    code = f'{secrets.randbelow(10 ** 6):06d}'
    pw.otp_hash, pw.otp_tries = _platform_code_hash(pw, code), 0
    pw.otp_expires_at = datetime.utcnow() + timedelta(minutes=PLATFORM_CODE_MINUTES)
    pw.otp_sends = (pw.otp_sends or 0) + 1
    send_sms_async(_normalize_tz_phone(Config.PLATFORM_PHONE),
                   f'SafeNet: your code to take TZS {pw.amount:,.0f} of SafeNet earnings to {pw.destination} is {code}. '
                   f'It expires in {PLATFORM_CODE_MINUTES} minutes. Never share it with anyone.')


def _refresh_platform_withdrawal(pw):
    """How Snippe's payout is doing. Caller commits."""
    if pw.status != 'sending':
        return
    try:
        if not pw.payout_id:                  # the answer to our request was lost: look for it by our reference
            age = datetime.utcnow() - (pw.processed_at or pw.created_at)
            if not pw.payout_ref or age < timedelta(minutes=PAYOUT_LOOKUP_MINUTES):
                return
            tx, complete = _snippe_payout_by_ref(pw.payout_ref, pw.created_at)
            if tx:
                pw.payout_id, pw.payout_error = str(tx.get('reference') or '')[:64] or None, None
                pw.payout_fee = Decimal(str(((tx.get('fees') or {}).get('value')) or 0))
            elif complete and age >= timedelta(minutes=PAYOUT_LOST_MINUTES):
                pw.status, pw.payout_error, pw.processed_at = 'failed', 'Snippe did not get the request, so nothing was sent.', datetime.utcnow()
            if not pw.payout_id:
                return
        data = snippe.get_payout(pw.payout_id, _platform_snippe_creds())
    except snippe.SnippeError as e:
        log.warning('platform payout %s check failed: %s', pw.payout_ref, e)
        return
    status = str((data or {}).get('status') or '').lower()
    if not status:
        return
    pw.payout_status = status.upper()[:16]
    if status in snippe.PAYOUT_DONE:
        pw.status, pw.processed_at = 'paid', datetime.utcnow()
    elif status in snippe.PAYOUT_FAILED:
        pw.status, pw.processed_at = 'failed', datetime.utcnow()
        pw.payout_error = f"Snippe: payout {(data or {}).get('failure_reason') or status}"[:255]
        notify(None, 'platform', (f'Earnings payout failed: TZS {pw.amount:,.0f}', pw.payout_error), people=_superadmins())


@app.route('/platform/earnings')
@login_required
@superadmin_required
def platform_earnings():
    for pw in PlatformWithdrawal.query.filter_by(status='sending').limit(20):
        _refresh_platform_withdrawal(pw)
    db.session.commit()
    problem = None
    if not snippe.is_configured(_platform_snippe_creds()):
        problem = "Add SafeNet's Snippe keys in Platform: Billing first: your earnings are sent from SafeNet's Snippe balance."
    elif not (_normalize_tz_phone(Config.PLATFORM_PHONE) and sms_is_configured()):
        problem = ('Set PLATFORM_PHONE in the .env file on the server (e.g. PLATFORM_PHONE=0712345678) and restart: '
                   'the code for every withdrawal goes to that phone.')
    pf = _day_period()
    profit = _platform_profit()
    return render_template('platform/earnings.html', profit=profit, within=_platform_profit(pf) if pf['on'] else profit, pf=pf,
                           problem=problem, banks=snippe.BANKS,
                           items=PlatformWithdrawal.query.filter(*_within(pf, PlatformWithdrawal.created_at))
                           .order_by(PlatformWithdrawal.created_at.desc()).limit(500 if pf['on'] else 50).all(),
                           code_phone=_normalize_tz_phone(Config.PLATFORM_PHONE))


@app.route('/platform/earnings/withdraw', methods=['POST'])
@login_required
@superadmin_required
def platform_withdraw():
    _check_csrf()
    code_phone = _normalize_tz_phone(Config.PLATFORM_PHONE)
    if not (code_phone and sms_is_configured() and snippe.is_configured(_platform_snippe_creds())):
        flash('Withdrawing needs SafeNet\'s Snippe keys and PLATFORM_PHONE in the server\'s .env.', 'danger')
        return redirect(url_for('platform_earnings'))
    if _rate_limited('wdpass', f'admin:{current_user.id}', 5, 15):
        flash('Too many wrong passwords. Please wait a few minutes and try again.', 'danger')
        return redirect(url_for('platform_earnings'))
    if not current_user.check_password(request.form.get('password') or ''):
        _rate_hit('wdpass', f'admin:{current_user.id}')
        db.session.commit()
        flash('Your password is not right.', 'danger')
        return redirect(url_for('platform_earnings'))
    try:
        amount = Decimal(str(int(request.form.get('amount') or 0)))
    except ValueError:
        amount = Decimal(0)
    method = 'bank' if request.form.get('method') == 'bank' else 'mobile'
    phone = _normalize_tz_phone(request.form.get('phone') or '')
    bank, account = request.form.get('bank_name') or '', (request.form.get('bank_account') or '').strip()[:40]
    name = (request.form.get('account_name') or '').strip()[:100]
    available = _platform_profit()['available']
    problem = None
    if amount < 1000:
        problem = 'Enter an amount of at least TZS 1,000.'
    elif amount > available:
        problem = f'You can take up to TZS {available:,.0f}.'
    elif method == 'mobile' and not phone:
        problem = 'Enter a valid mobile money number, e.g. 0712 345 678.'
    elif method == 'bank' and not (bank in snippe.BANKS and account and name):
        problem = 'Choose the bank and enter the account number and the name on the account.'
    if problem:
        flash(problem, 'danger')
        return redirect(url_for('platform_earnings'))
    pw = PlatformWithdrawal(amount=amount, method=method, phone=phone if method == 'mobile' else None, account_name=name or None,
                            bank_name=bank if method == 'bank' else None, bank_account=account if method == 'bank' else None,
                            created_by_id=current_user.id)
    db.session.add(pw)
    db.session.flush()
    _send_platform_code(pw)
    db.session.commit()
    for admin in Admin.query.filter_by(is_superadmin=True, is_active=True):
        send_mail(admin.email, f'SafeNet earnings withdrawal: TZS {amount:,.0f}',
                  f'{current_user.username} asked to take TZS {amount:,.0f} of SafeNet earnings to {pw.destination}. '
                  f'A code was sent by SMS to the platform phone. If this wasn\'t you, change your password now.\n')
    return redirect(url_for('platform_withdraw_confirm', pid=pw.id))


@app.route('/platform/earnings/<int:pid>/confirm', methods=['GET', 'POST'])
@login_required
@superadmin_required
def platform_withdraw_confirm(pid):
    pw = db.get_or_404(PlatformWithdrawal, pid)
    if pw.status != 'verifying':
        return redirect(url_for('platform_earnings'))
    if request.method == 'POST':
        _check_csrf()
        action = request.form.get('action')
        if action == 'resend':
            if (pw.otp_sends or 0) >= 3:
                flash('No more codes for this withdrawal. Start again.', 'danger')
            else:
                _send_platform_code(pw)
                flash('A new code was sent.', 'info')
            db.session.commit()
            return redirect(url_for('platform_withdraw_confirm', pid=pid))
        if action == 'cancel':
            pw.status, pw.otp_hash = 'cancelled', None
            db.session.commit()
            flash('Withdrawal cancelled.', 'info')
            return redirect(url_for('platform_earnings'))
        code = re.sub(r'\D', '', request.form.get('code') or '')
        if not pw.otp_hash or pw.otp_expires_at < datetime.utcnow():
            flash('The code has expired. Ask for a new one.', 'danger')
            return redirect(url_for('platform_withdraw_confirm', pid=pid))
        if (pw.otp_tries or 0) >= 5:
            flash('Too many wrong codes. Ask for a new one.', 'danger')
            return redirect(url_for('platform_withdraw_confirm', pid=pid))
        if not hmac.compare_digest(pw.otp_hash, _platform_code_hash(pw, code)):
            pw.otp_tries = (pw.otp_tries or 0) + 1
            db.session.commit()
            flash('That code is not right.', 'danger')
            return redirect(url_for('platform_withdraw_confirm', pid=pid))
        # the right code: check what's available again (one at a time), then send
        pw = PlatformWithdrawal.query.filter_by(id=pid).with_for_update().populate_existing().one()
        if pw.status != 'verifying':
            db.session.rollback()
            return redirect(url_for('platform_earnings'))
        available = _platform_profit()['available']
        if pw.amount > available:
            pw.status, pw.otp_hash, pw.payout_error = 'cancelled', None, 'More than the earnings available'
            db.session.commit()
            flash(f'You can take up to TZS {available:,.0f}.', 'danger')
            return redirect(url_for('platform_earnings'))
        # one reference per withdrawal: Snippe's idempotency key, so a second send of it is refused
        pw.otp_hash, pw.payout_ref = None, pw.payout_ref or f'PW{pw.id}X{secrets.token_hex(3).upper()}'
        creds = _platform_snippe_creds()
        target = dict(bank=pw.bank_name, account=pw.bank_account) if pw.method == 'bank' else dict(phone=pw.phone)
        pw.status, pw.processed_at = 'sending', datetime.utcnow()      # saved before the money can leave
        db.session.commit()
        try:
            tx = snippe.create_payout(pw.amount, pw.payout_ref, creds, pw.account_name or 'SafeNet', narration='SafeNet earnings',
                                      webhook_url=_link('snippe_webhook') if creds.webhook_key else None, **target)
        except snippe.SnippeError as e:
            if not _payout_refused(e):
                pw.payout_error = 'Snippe gave no clear answer. SafeNet is checking whether the money left.'
                db.session.commit()
                flash(f'Snippe gave no clear answer, so the money may have left. Open this page again in {PAYOUT_LOST_MINUTES} minutes '
                      'to see whether it did, before you withdraw again.', 'warning')
                return redirect(url_for('platform_earnings'))
            pw.status, pw.payout_error, pw.processed_at = 'failed', f'Snippe: {e}'[:255], datetime.utcnow()
            db.session.commit()
            flash(f'Snippe did not send it: {e}', 'danger')
            return redirect(url_for('platform_earnings'))
        pw.status, pw.payout_id = 'sending', str(tx.get('reference') or '')[:64] or None
        pw.payout_status = str(tx.get('status') or 'pending').upper()[:16]
        pw.payout_fee = Decimal(str(((tx.get('fees') or {}).get('value')) or 0))
        if pw.payout_status.lower() in snippe.PAYOUT_DONE:
            pw.status, pw.processed_at = 'paid', datetime.utcnow()
        db.session.commit()
        flash(f'TZS {pw.amount:,.0f} is on its way to {pw.destination}.', 'success')
        return redirect(url_for('platform_earnings'))
    phone = _normalize_tz_phone(Config.PLATFORM_PHONE) or ''
    return render_template('platform/earnings_confirm.html', pw=pw, masked=f'0{phone[3:6]} ••• {phone[-3:]}' if phone else '',
                           minutes=PLATFORM_CODE_MINUTES, can_resend=(pw.otp_sends or 0) < 3)


# ---------------------------------------------------------------------------
# Reconcile SafeNet's books with its Snippe account. The account is shared with other projects, so only transactions
# whose reference is SafeNet's (kept in Snippe's metadata.order_reference) count.
# ---------------------------------------------------------------------------
SAFENET_REF = re.compile(r'^(SN|SB|DP)[0-9A-F]{12}$|^(WD|PW|AG)\d+X[0-9A-F]{6}$')
RECONCILE_PERIODS = (('7', 'Last 7 days', 7), ('30', 'Last 30 days', 30), ('90', 'Last 90 days', 90), ('all', 'All time', None))
_reconcile_cache = {}


def _snippe_money(item, *keys):
    """A Snippe money field as a Decimal, e.g. ('settlement', 'net') -> 491; 0 if it isn't there."""
    for key in keys:
        item = item.get(key) if isinstance(item, dict) else None
    if isinstance(item, dict):
        item = item.get('value')
    try:
        return Decimal(str(item)) if item is not None else Decimal(0)
    except ArithmeticError:
        return Decimal(0)


def _snippe_time(text):
    try:
        return datetime.strptime((text or '')[:19], '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        return None


def _by_reference(model, column, refs):
    found, refs = {}, list(refs)
    for i in range(0, len(refs), 500):
        for row in model.query.filter(column.in_(refs[i:i + 500])):
            found[getattr(row, column.key)] = row
    return found


SNIPPE_NETWORKS = {'mpesa': 'M-Pesa', 'airtel': 'Airtel Money', 'mixx_by_yas': 'Mixx by Yas', 'halopesa': 'HaloPesa'}


def _cancelled_rows(found, pays):
    """Payments Snippe shows as cancelled, with the business and site each belongs to, newest first. `retried`: the
    same phone paid successfully within 2 hours after, so that customer most likely lost nothing."""
    phone_of = lambda item: (item.get('customer') or {}).get('phone')
    paid_at = {}
    for x in pays:
        if x.get('status') == 'completed' and _snippe_time(x.get('created_at')):
            paid_at.setdefault(phone_of(x), []).append(_snippe_time(x.get('created_at')))
    sites, rows = {}, []
    for c in found:
        item, at = c['item'], c['at']
        site_id = getattr(item, 'site_id', None)
        if site_id and site_id not in sites:
            sites[site_id] = db.session.get(Site, site_id)
        site = sites.get(site_id)
        rows.append(dict(
            ref=c['ref'], at=at, amount=c['amount'], phone=c['phone'],
            kind='Guest payment' if isinstance(item, Payment) else 'Subscription' if isinstance(item, SubscriptionPayment) else 'Deposit',
            business=item.tenant.name if item.tenant else '-', tenant_id=item.tenant_id, site=site.name if site else None,
            network=SNIPPE_NETWORKS.get((c['x'].get('channel') or {}).get('provider'), (c['x'].get('channel') or {}).get('provider') or '-'),
            safenet=item.status,
            retried=bool(at) and any(at <= t <= at + timedelta(hours=2) for t in paid_at.get(phone_of(c['x']), ()))))
    rows.sort(key=lambda r: r['at'] or datetime.min, reverse=True)
    return rows


def _cancelled_summary(rows):
    """Cancelled payments per business and site: all of them, and those the customer didn't pay again (money that
    may be held at Snippe)."""
    zero, groups = Decimal(0), {}
    for r in rows:
        g = groups.setdefault((r['business'], r['site'] or ''), dict(business=r['business'], site=r['site'], n=0, total=zero, open_n=0, open=zero))
        g['n'] += 1
        g['total'] += r['amount']
        if not r['retried']:
            g['open_n'] += 1
            g['open'] += r['amount']
    return sorted(groups.values(), key=lambda g: (-g['open'], g['business'], g['site'] or ''))


def _reconcile_snippe(days):
    """SafeNet's transactions at Snippe against SafeNet's own records, for the last `days` (None: all time)."""
    creds = _platform_snippe_creds()
    since = datetime.utcnow() - timedelta(days=days) if days else None
    since_iso = since.strftime('%Y-%m-%dT%H:%M:%S') if since else None
    pays, pays_complete = snippe.list_payments(creds, since_iso)
    outs, outs_complete = snippe.list_payouts(creds, since_iso)
    ref_of = lambda item: str((item.get('metadata') or {}).get('order_reference') or '')
    recent = lambda item: not since or (_snippe_time(item.get('created_at')) or datetime.max) >= since
    pays = [x for x in pays if recent(x) and ref_of(x)]
    outs = [x for x in outs if recent(x) and ref_of(x)]
    guests = _by_reference(Payment, Payment.reference, {ref_of(x) for x in pays})
    subs = _by_reference(SubscriptionPayment, SubscriptionPayment.reference, {ref_of(x) for x in pays})
    deps = _by_reference(WalletDeposit, WalletDeposit.reference, {ref_of(x) for x in pays})
    wds = _by_reference(Withdrawal, Withdrawal.payout_ref, {ref_of(x) for x in outs})
    pws = _by_reference(PlatformWithdrawal, PlatformWithdrawal.payout_ref, {ref_of(x) for x in outs})
    aws = _by_reference(AgentWithdrawal, AgentWithdrawal.payout_ref, {ref_of(x) for x in outs})
    zero = Decimal(0)
    snp = dict(agent_n=0, agent_total=zero, guest_n=0, guest=zero, sub_n=0, sub=zero, dep_n=0, dep=zero, fees=zero, net=zero, out_n=0, out=zero, out_fees=zero, out_total=zero, own_n=0, own_total=zero)
    problems, cancelled = [], []
    problem = lambda what, ref, at_snippe, at_safenet, fix=None: problems.append(
        dict(what=what, ref=ref, snippe=at_snippe, safenet=at_safenet, fix=fix))
    for x in pays:
        ref, status = ref_of(x), x.get('status') or '?'
        p, sp, dep = guests.get(ref), subs.get(ref), deps.get(ref)
        ours = p if p and p.provider == 'snippe' and p.provider_account == 'platform' else sp if sp and sp.method == 'snippe' else dep if dep and dep.method == 'snippe' else None
        gross = _snippe_money(x, 'settlement', 'gross') or _snippe_money(x, 'amount')
        if not ours:
            if SAFENET_REF.match(ref) and status == 'completed' and not (p or sp or dep):
                problem("Paid at Snippe with a SafeNet reference SafeNet doesn't have", ref, f'completed {gross:,.0f}', 'not found')
            continue
        expected = ours.charged if p else ours.pushed
        if status == 'cancelled':                         # the network may still have taken the money: Snippe settles it later
            cancelled.append(dict(item=ours, ref=ref, x=x, amount=gross, at=_snippe_time(x.get('created_at')),
                                  phone=(x.get('customer') or {}).get('phone') or getattr(ours, 'phone', None)))
        if status == 'completed':
            fees = _snippe_money(x, 'settlement', 'fees')
            net = _snippe_money(x, 'settlement', 'net') or gross - fees
            kind = 'guest' if p else 'sub' if sp else 'dep'
            snp[kind + '_n'] += 1
            snp[kind] += gross
            snp['fees'] += fees
            snp['net'] += net
            if ours.status != 'paid':
                problem('Paid at Snippe, not paid in SafeNet', ref, f'completed {gross:,.0f}', f'{ours.status} {expected:,.0f}',
                        fix=ref if ours.status in ('pending', 'failed') else None)
            elif gross != expected:
                problem('Different amount', ref, f'completed {gross:,.0f}', f'paid {expected:,.0f}')
        elif ours.status == 'paid':
            problem('Paid in SafeNet, not at Snippe', ref, f'{status} {gross:,.0f}', f'paid {expected:,.0f}')
    cancelled = _cancelled_rows(cancelled, pays)
    for x in outs:
        ref, status = ref_of(x), x.get('status') or '?'
        w = wds.get(ref)
        amount = _snippe_money(x, 'amount')
        pw = pws.get(ref)
        if pw:                                            # SafeNet's own earnings taken out
            if status in ('completed', 'pending'):
                snp['own_n'] += 1
                snp['own_total'] += _snippe_money(x, 'total') or amount + _snippe_money(x, 'fees')
                if status == 'completed' and pw.status != 'paid':
                    problem('Earnings payout sent by Snippe, not paid in SafeNet', ref, f'completed {amount:,.0f}', f'{pw.status} {pw.amount:,.0f}')
            elif pw.status in ('paid', 'sending'):
                problem('Earnings payout paid in SafeNet, not at Snippe', ref, f'{status} {amount:,.0f}', f'{pw.status} {pw.amount:,.0f}')
            continue
        aw = aws.get(ref)
        if aw:                                            # an agent's profit
            if status in ('completed', 'pending'):
                snp['agent_n'] += 1
                snp['agent_total'] += _snippe_money(x, 'total') or amount + _snippe_money(x, 'fees')
                if status == 'completed' and aw.status != 'paid':
                    problem('Agent payout sent by Snippe, not paid in SafeNet', ref, f'completed {amount:,.0f}', f'{aw.status} {aw.sent_amount:,.0f}')
                elif amount != aw.sent_amount:
                    problem('Different payout amount', ref, f'{status} {amount:,.0f}', f'{aw.status} {aw.sent_amount:,.0f}')
            elif aw.status in ('paid', 'sending'):
                problem('Agent payout paid in SafeNet, not at Snippe', ref, f'{status} {amount:,.0f}', f'{aw.status} {aw.sent_amount:,.0f}')
            continue
        if not w or w.payout_provider != 'snippe':
            if SAFENET_REF.match(ref) and status in ('completed', 'pending') and not w:
                problem("Payout at Snippe with a SafeNet reference SafeNet doesn't have", ref, f'{status} {amount:,.0f}', 'not found')
            continue
        if status in ('completed', 'pending'):            # Snippe takes payout + fee from the balance straight away
            fees = _snippe_money(x, 'fees')
            snp['out_n'] += 1
            snp['out'] += amount
            snp['out_fees'] += fees
            snp['out_total'] += _snippe_money(x, 'total') or amount + fees
            if status == 'completed' and w.status != 'paid':
                problem('Payout sent by Snippe, not paid in SafeNet', ref, f'completed {amount:,.0f}', f'{w.status} {w.amount:,.0f}')
            elif amount != w.sent_amount:
                problem('Different payout amount', ref, f'{status} {amount:,.0f}', f'{w.status} {w.sent_amount:,.0f}')
        elif w.status in ('paid', 'sending'):
            problem('Payout paid in SafeNet, not at Snippe', ref, f'{status} {amount:,.0f}', f'{w.status} {w.amount:,.0f}')

    # SafeNet's side of the same period
    late = lambda col: col >= since if since else true()
    paid_guests = Payment.query.filter(Payment.status == 'paid', Payment.provider == 'snippe',
                                       Payment.provider_account == 'platform', late(Payment.created_at))
    paid_subs = SubscriptionPayment.query.filter(SubscriptionPayment.status == 'paid', SubscriptionPayment.method == 'snippe',
                                                 late(SubscriptionPayment.created_at))
    paid_deps = WalletDeposit.query.filter(WalletDeposit.status == 'paid', WalletDeposit.method == 'snippe', late(WalletDeposit.created_at))
    sent = Withdrawal.query.filter(Withdrawal.payout_provider == 'snippe', Withdrawal.status.in_(('paid', 'sending')),
                                   late(Withdrawal.created_at))
    total = lambda q, col: Decimal(str(q.with_entities(func.coalesce(func.sum(col), 0)).scalar()))
    ours = dict(guest_n=paid_guests.count(), guest=total(paid_guests, Payment.amount) + total(paid_guests, Payment.customer_fee),
                customer_fees=total(paid_guests, Payment.customer_fee), platform_fees=total(paid_guests, Payment.fee_amount),
                tenants_net=total(paid_guests, Payment.net_amount),
                sub_n=paid_subs.count(), sub=total(paid_subs, SubscriptionPayment.amount - SubscriptionPayment.balance_amount
                                                   + SubscriptionPayment.fee_amount),
                dep_n=paid_deps.count(), dep=total(paid_deps, WalletDeposit.amount + WalletDeposit.fee_amount),
                out_n=sent.count(), out=total(sent, Withdrawal.amount) - total(sent, Withdrawal.fee_charged),
                out_fees=total(sent, Withdrawal.payout_fee))
    # paid in SafeNet but not among Snippe's transactions at all (only when every page of the period was read;
    # the first hour is left out: a payment made just before the period may show at Snippe a moment later)
    margin = (since + timedelta(hours=1)) if since else None
    seen = {ref_of(x) for x in pays}
    if pays_complete:
        for p in paid_guests.filter(Payment.created_at >= margin) if margin else paid_guests:
            if p.reference not in seen:
                problem('Paid in SafeNet, not at Snippe', p.reference, 'not found', f'paid {p.charged:,.0f}')
        for sp in paid_subs.filter(SubscriptionPayment.created_at >= margin) if margin else paid_subs:
            if sp.reference not in seen:
                problem('Paid in SafeNet, not at Snippe', sp.reference, 'not found', f'paid {sp.pushed:,.0f}')
        for dep in paid_deps.filter(WalletDeposit.created_at >= margin) if margin else paid_deps:
            if dep.reference not in seen:
                problem('Paid in SafeNet, not at Snippe', dep.reference, 'not found', f'paid {dep.pushed:,.0f}')
    if outs_complete:
        seen = {ref_of(x) for x in outs}
        for w in sent.filter(Withdrawal.created_at >= margin) if margin else sent:
            if w.payout_ref not in seen:
                problem('Payout paid in SafeNet, not at Snippe', w.payout_ref or f'withdrawal {w.id}', 'not found',
                        f'{w.status} {w.amount:,.0f}')
    try:
        account = snippe.balance(creds)
        account_balance = _snippe_money(account, 'balance')
    except snippe.SnippeError:
        account_balance = None
    return dict(snippe=snp, ours=ours, problems=problems, cancelled=cancelled, cancelled_by=_cancelled_summary(cancelled), complete=pays_complete and outs_complete,
                in_snippe=snp['net'] - snp['out_total'] - snp['own_total'] - snp['agent_total'], account_balance=account_balance,
                owed=sum((tenant_balance(t.id)[0] for t in Tenant.query.all()), zero) + agents.total_owed() if not days else None,
                at=datetime.utcnow())


@app.route('/platform/reconcile')
@login_required
@superadmin_required
def platform_reconcile():
    period = request.args.get('period', '30')
    days = next((d for key, _, d in RECONCILE_PERIODS if key == period), 30)
    if not snippe.is_configured(_platform_snippe_creds()):
        flash("Add SafeNet's Snippe keys in Platform: Billing first.", 'warning')
        return redirect(url_for('platform_billing'))
    cached = _reconcile_cache.get(days)
    if cached and not request.args.get('refresh') and (datetime.utcnow() - cached['at']).total_seconds() < 120:
        report = cached           # Snippe allows 60 requests a minute: a reload doesn't read everything again
    else:
        try:
            report = _reconcile_cache[days] = _reconcile_snippe(days)
        except snippe.SnippeError as e:
            flash(f'Snippe did not answer: {e}', 'danger')
            report = None
    return render_template('platform/reconcile.html', report=report, period=period, periods=RECONCILE_PERIODS)


@app.route('/platform/reconcile/fix', methods=['POST'])
@login_required
@superadmin_required
def platform_reconcile_fix():
    """A payment Snippe completed but SafeNet has as pending or failed: checked with Snippe again, then settled
    (the guest's code is made and sent, or the subscription is added)."""
    _check_csrf()
    ref = (request.form.get('ref') or '')[:20]
    period = request.form.get('period', '30')
    item = Payment.query.filter_by(reference=ref).first() or SubscriptionPayment.query.filter_by(reference=ref).first() \
        or WalletDeposit.query.filter_by(reference=ref).first()
    if not item or item.status not in ('pending', 'failed'):
        flash('Nothing to fix for that payment.', 'info')
        return redirect(url_for('platform_reconcile', period=period))
    creds = _platform_snippe_creds()
    try:
        record = snippe.get_payment(item.provider_id, creds) if item.provider_id else snippe.find_payment(ref, creds, pages=25)
    except snippe.SnippeError as e:
        flash(f'Snippe did not answer: {e}', 'danger')
        return redirect(url_for('platform_reconcile', period=period))
    if not record or record.get('status') != 'completed':
        flash(f"Snippe doesn't show {ref} as completed.", 'warning')
        return redirect(url_for('platform_reconcile', period=period))
    item.status, item.message = 'pending', None
    item.provider_id = item.provider_id or str(record.get('reference') or '')[:64] or None
    db.session.commit()
    item = (_refresh_payment if isinstance(item, Payment) else _refresh_subscription if isinstance(item, SubscriptionPayment)
            else _refresh_deposit)(ref, force=True)
    _reconcile_cache.clear()
    flash(f'{ref} is now {item.status}.' if item else f'{ref} could not be checked.', 'success' if item and item.status == 'paid' else 'warning')
    return redirect(url_for('platform_reconcile', period=period))


@app.route('/platform/payouts/<int:wid>/send', methods=['GET', 'POST'])
@login_required
@superadmin_required
def send_payout(wid):
    """Pay a withdrawal from SafeNet's Snippe or ClickPesa balance: check first (receiver, fee, balance), then send."""
    w = Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().first_or_404()
    back = redirect(url_for('platform_payouts'))
    if w.status != 'requested':
        db.session.rollback()
        flash('This withdrawal was already processed.', 'warning')
        return back
    options = _payout_options(w)
    via = request.values.get('via') or (options[0] if options else None)
    if via not in options:
        db.session.rollback()
        flash('No payout service that can send this is set up. Pay it by hand, then mark it paid with the reference.', 'warning')
        return back
    if not w.payout_ref:
        w.payout_ref = f'WD{w.id}X{secrets.token_hex(3).upper()}'
    if request.method == 'GET':          # check first: receiver, fee, balance
        try:
            if via == 'snippe':
                creds = _platform_snippe_creds()
                bank = request.values.get('bank') or (w.bank_name if w.bank_name in snippe.BANKS else '')
                db.session.commit()
                info = {}
                for key, call in (('fee', lambda: snippe.payout_fee(w.amount, creds)), ('balance', lambda: snippe.balance(creds))):
                    try:
                        info[key] = call()
                    except snippe.SnippeError as e:
                        log.info('snippe %s for payout %s: %s', key, wid, e)
                fee = (info.get('fee') or {}).get('fee_amount')
                return render_template('platform/payout_send.html', w=w, via=via, options=options, names=paylib.PROVIDERS,
                                       snippe_info=info, name=w.account_name or w.tenant.name, bank=bank, banks=snippe.BANKS,
                                       preview=None, providers=[], fee_due=_fee_estimate(w, fee))
            providers, provider_code = [], None
            if w.method == 'lipa':
                providers = clickpesa.lipa_namba_providers()
                provider_code = _lipa_provider_code(providers, w.lipa_network, request.values.get('provider'))
            target = dict(phone=w.phone) if w.method == 'mobile' else dict(lipa_namba=w.lipa_namba, provider_code=provider_code)
            db.session.commit()
            preview = clickpesa.preview_payout(w.amount, w.payout_ref, **target) if (w.method == 'mobile' or provider_code) else None
            return render_template('platform/payout_send.html', w=w, via=via, options=options, names=paylib.PROVIDERS,
                                   preview=preview, providers=providers, provider_code=provider_code,
                                   fee_due=_fee_estimate(w, (preview or {}).get('fee')))
        except (clickpesa.ClickPesaError, snippe.SnippeError) as e:
            db.session.rollback()
            flash(f'{paylib.PROVIDERS[via]}: {e}', 'danger')
            return back
    _check_csrf()
    error = _send_payout_now(w, via, bank=request.values.get('bank'), provider=request.values.get('provider'))
    if error:
        flash(error, 'danger')
        return back if not error.startswith('Choose') else redirect(url_for('send_payout', wid=w.id, via=via))
    if w.payout_unclear:
        flash(f'{paylib.PROVIDERS[via]} gave no clear answer, so the money may have left. SafeNet checks by itself and shows it here within '
              f'about {PAYOUT_LOST_MINUTES} minutes. Do not pay it another way meanwhile.', 'warning')
        return back
    flash(f'{w.tenant.currency} {w.sent_amount:,.0f} sent to {w.destination} (fee {w.fee_charged or 0:,.0f}, paid by the business).' if w.status == 'paid' else
          f'Payout to {w.destination} accepted by {paylib.PROVIDERS[via]}. It shows as paid once {paylib.PROVIDERS[via]} confirms it.',
          'success')
    return back


def _fee_estimate(w, fee):
    """The fee the business will pay, for the check page (what was fixed already, else the provider's figure)."""
    if w.fee_charged is not None:
        return w.fee_charged
    try:
        return Decimal(math.ceil(Decimal(str(fee)))) if fee is not None else None
    except Exception:
        return None


def _payout_fee_due(w, lookup):
    """The payout fee the business pays (taken from what it receives): the provider's fee for the amount, in whole
    shillings, rounded up. Asked once; a retry sends the same amount. None when the provider didn't say."""
    if w.fee_charged is None:
        try:
            fee = lookup()
        except (clickpesa.ClickPesaError, snippe.SnippeError):
            raise
        except Exception:                   # an unexpected reply
            fee = None
        if fee is None:
            return None
        if isinstance(fee, dict):
            fee = fee.get('value')
        w.fee_charged = Decimal(math.ceil(Decimal(str(fee or 0))))
    return w.fee_charged


def _payout_fee_problem(w, fee):
    wid = w.id
    db.session.rollback()
    msg = ("The payout service didn't say what the fee is, so nothing was sent. Try again." if fee is None else
           f'The fee ({fee:,.0f}) is more than the withdrawal, so nothing was sent.')
    Withdrawal.query.filter_by(id=wid).update({'payout_error': msg[:255]})
    db.session.commit()
    return msg


def _send_payout_now(w, via, bank=None, provider=None):
    """Send a withdrawal (status 'requested', row locked) through `via`. Commits. Returns None, or why it wasn't sent
    (then it stays in the platform admin's queue). Without a clear answer it stays 'sending' until the payout is found
    at the provider (_find_unclear_payout), so it can't be paid twice."""
    wid, asked = w.id, False

    def asking():                # saved before the money can leave: a lost answer, or a restart, can't hide it
        nonlocal asked
        w.status, w.payout_provider, w.payout_started_at, asked = 'sending', via, datetime.utcnow(), True
        w.payout_id = w.payout_status = w.payout_error = None
        if current_user and getattr(current_user, 'is_authenticated', False) and current_user.is_superadmin:
            w.processed_by_id = current_user.id
        db.session.commit()

    def answered():              # the row as it is now, locked
        return Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().one()

    fee_before = w.fee_charged
    if not w.payout_ref:
        w.payout_ref = f'WD{w.id}X{secrets.token_hex(3).upper()}'
    try:
        if via == 'snippe':
            creds = _platform_snippe_creds()
            bank = bank or (w.bank_name if w.bank_name in snippe.BANKS else '')
            name = w.account_name or w.tenant.name
            if w.method == 'bank' and bank not in snippe.BANKS:
                db.session.rollback()
                return 'Choose the bank.'
            target = dict(bank=bank, account=w.bank_account) if w.method == 'bank' else dict(phone=w.phone)
            fee = _payout_fee_due(w, lambda: (snippe.payout_fee(w.amount, creds) or {}).get('fee_amount'))
            if fee is None or w.amount - fee < 1:
                return _payout_fee_problem(w, fee)
            if w.amount - fee < SNIPPE_PAYOUT_MIN:
                wid_, msg = w.id, (f'Snippe sends at least {SNIPPE_PAYOUT_MIN:,}: {w.amount:,.0f} less its {fee:,.0f} fee is '
                                   f'{w.amount - fee:,.0f}. Pay it by hand, or reject it.')
                db.session.rollback()
                Withdrawal.query.filter_by(id=wid_).update({'payout_error': msg[:255]})
                db.session.commit()
                return msg
            asking()
            tx = snippe.create_payout(w.amount - fee, w.payout_ref, creds, name, narration=f'SafeNet earnings {w.tenant.name}',
                                      webhook_url=_link('snippe_webhook') if creds.webhook_key else None, **target)
            w = answered()
            w.payout_id = str(tx.get('reference') or '')[:64] or None
            w.payout_status = str(tx.get('status') or 'pending').upper()[:16]
            w.payout_fee = Decimal(str(((tx.get('fees') or {}).get('value')) or 0))
            w.payout_receiver = name[:100]
            done = w.payout_status.lower() in snippe.PAYOUT_DONE
            settled_ref = w.payout_id or w.payout_ref
        else:
            provider_code = None
            if w.method == 'lipa':
                provider_code = _lipa_provider_code(clickpesa.lipa_namba_providers(), w.lipa_network, provider)
                if not provider_code:
                    db.session.rollback()
                    return 'Choose the Lipa Namba provider.'
            target = dict(phone=w.phone) if w.method == 'mobile' else dict(lipa_namba=w.lipa_namba, provider_code=provider_code)
            fee = _payout_fee_due(w, lambda: (clickpesa.preview_payout(w.amount, w.payout_ref, **target) or {}).get('fee'))
            if fee is None or w.amount - fee < 1:
                return _payout_fee_problem(w, fee)
            asking()
            tx = clickpesa.create_payout(w.amount - fee, w.payout_ref, **target)
            w = answered()
            w.payout_status = str(tx.get('status') or 'AUTHORIZED')[:16]
            w.payout_fee = Decimal(str(tx.get('fee') or 0))
            w.payout_receiver = str((tx.get('beneficiary') or {}).get('accountName') or '')[:100] or None
            done = w.payout_status in clickpesa.PAYOUT_DONE
            settled_ref = str(tx.get('id') or w.payout_ref)
    except (clickpesa.ClickPesaError, snippe.SnippeError) as e:
        db.session.rollback()
        msg = f'{paylib.PROVIDERS[via]}: {e}'
        log.warning('payout for withdrawal %s: %s', wid, msg)
        if asked and not _payout_refused(e):         # the money may have left: stays 'sending' until it's found
            Withdrawal.query.filter_by(id=wid).update(
                {'payout_error': f'{paylib.PROVIDERS[via]} gave no clear answer. SafeNet is checking whether the money left.'})
            db.session.commit()
            return None
        changes = {'payout_error': msg[:255], 'status': 'requested'}
        if asked:                                    # refused: a fresh reference next time
            changes.update(payout_ref=None, fee_charged=fee_before)
        Withdrawal.query.filter_by(id=wid).update(changes)
        db.session.commit()
        return msg
    if done and w.status == 'sending':
        _finish_withdrawal(w, 'paid', reference=settled_ref[:64])
    db.session.commit()
    return None


@app.route('/platform/payouts/<int:wid>/check', methods=['POST'])
@login_required
@superadmin_required
def check_payout(wid):
    _check_csrf()
    w = Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().first_or_404()
    _refresh_withdrawal(w)
    db.session.commit()
    flash({'paid': 'The payout went through.', 'requested': f'The payout did not go through ({w.payout_error}).'}
          .get(w.status, 'No answer about it yet. SafeNet keeps checking by itself.' if w.payout_unclear else
               f'Still being sent ({paylib.PROVIDERS.get(w.payout_provider or "clickpesa")}: {w.payout_status or "pending"}).'),
          'success' if w.status == 'paid' else 'warning')
    return redirect(url_for('platform_payouts'))


@app.route('/platform/payouts/<int:wid>', methods=['POST'])
@login_required
@superadmin_required
def process_payout(wid):
    _check_csrf()
    w = Withdrawal.query.filter_by(id=wid).with_for_update().populate_existing().first_or_404()
    if w.status != 'requested':
        flash('This withdrawal was already processed.', 'warning')
        return redirect(url_for('platform_payouts'))
    action = request.form.get('action')
    reference = (request.form.get('reference') or '').strip()[:64]
    note = (request.form.get('note') or '').strip()[:255]
    if action == 'paid':
        if not reference:
            db.session.rollback()
            flash('Enter the payout transaction reference.', 'danger')
            return redirect(url_for('platform_payouts'))
        _finish_withdrawal(w, 'paid', reference=reference, note=note)
    elif action == 'reject':
        _finish_withdrawal(w, 'rejected', note=note)
    else:
        abort(400)
    db.session.commit()
    flash(f'Withdrawal marked {w.status}.', 'success')
    return redirect(url_for('platform_payouts'))


@app.route('/platform/tenants/<int:tid>/fee', methods=['POST'])
@login_required
@superadmin_required
def platform_tenant_fee(tid):
    _check_csrf()
    tenant = db.get_or_404(Tenant, tid)
    raw = (request.form.get('fee_percent') or '').strip()
    try:
        tenant.fee_percent = None if raw == '' else Decimal(raw)
        if tenant.fee_percent is not None and not (0 <= tenant.fee_percent <= 50):
            raise ValueError
    except (ArithmeticError, ValueError):
        flash('Enter a fee between 0 and 50 %, or leave it empty for the default.', 'danger')
        return redirect(url_for('platform_tenants'))
    db.session.commit()
    flash(f'{tenant.name}: platform fee set to {_fee_percent(tenant)} %.', 'success')
    return redirect(url_for('platform_tenants'))


# ---------------------------------------------------------------------------
# Routers over the WireGuard VPN (phase 4)
# ---------------------------------------------------------------------------
ROUTER_VENDORS = [('mikrotik', 'MikroTik (RouterOS 7)'), ('other', 'Other WireGuard-capable router')]


def _wg_keypair():
    key = X25519PrivateKey.generate()
    private = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(private).decode(), base64.b64encode(public).decode()


def _next_tunnel_ip():
    net = ipaddress.ip_network(Config.WG_SUBNET)
    used = {r for (r,) in db.session.query(Router.tunnel_ip)} | {Config.WG_SERVER_IP}
    used |= {n for (n,) in db.session.query(Nas.nasname)}
    first = int(net.network_address) + 256          # x.x.0.* is kept for the hub
    for value in range(first, int(net.broadcast_address)):
        ip = str(ipaddress.ip_address(value))
        if ip not in used and not ip.endswith(('.0', '.255')):
            return ip
    raise RuntimeError('VPN address space is full')


def _router_online(router):
    return bool(router.last_handshake_at and (datetime.utcnow() - router.last_handshake_at).total_seconds() < 180)


@app.route('/routers')
@login_required
@role_required('admin')
def routers():
    items = scoped(Router).order_by(Router.created_at.desc()).all()
    return render_template('routers/list.html', routers=items, vendors=ROUTER_VENDORS, online=_router_online,
                           hub=db.session.get(VpnServer, 1))


@app.route('/routers/add', methods=['POST'])
@login_required
@role_required('admin')
def add_router():
    _check_csrf()
    if _plan_limit_reached(current_tenant(), 'routers'):
        flash(tr('Your plan does not allow more routers. Upgrade on the Billing page.'), 'warning')
        return redirect(url_for('routers'))
    name = (request.form.get('name') or '').strip()[:64]
    vendor = request.form.get('vendor') if request.form.get('vendor') in dict(ROUTER_VENDORS) else 'mikrotik'
    if not name:
        flash(tr('Give the router a name.'), 'danger')
        return redirect(url_for('routers'))
    private, public = _wg_keypair()
    tunnel_ip = _next_tunnel_ip()
    nas = Nas(tenant_id=tenant_id(), nasname=tunnel_ip, shortname=re.sub(r'[^A-Za-z0-9_-]+', '-', name)[:32] or 'router',
              type='other', secret=secrets.token_urlsafe(18), vendor=vendor if vendor == 'mikrotik' else 'standard',
              description=f'VPN router: {name}', is_active=True, site_id=_site_from_form().id)
    db.session.add(nas)
    db.session.flush()
    router = Router(tenant_id=tenant_id(), name=name, vendor=vendor, tunnel_ip=tunnel_ip, public_key=public,
                    private_key_enc=secretbox.encrypt(private), nas_id=nas.id, site_id=nas.site_id)
    db.session.add(router)
    db.session.commit()
    flash(tr('Router "{name}" added with VPN address {ip}. Paste the setup script into the router.', name=name, ip=tunnel_ip), 'success')
    return redirect(url_for('router_script', router_id=router.id))


@app.route('/routers/<int:router_id>/script')
@login_required
@role_required('admin')
def router_script(router_id):
    return render_template('routers/script.html', **_router_setup(owned_or_404(Router, router_id)))


def _router_setup(router):
    """Everything the set-up script of a VPN router needs (the web page and the mobile app)."""
    hub = db.session.get(VpnServer, 1)
    site = db.session.get(Site, router.site_id) if router.site_id else None
    site = site if site is not None and site.tenant_id == router.tenant_id else tenant_sites(router.tenant_id)[0]
    if not site.portal_token:
        site.portal_token = secrets.token_urlsafe(12)[:16]
        db.session.commit()
    base = Config.PUBLIC_URL or request.host_url.rstrip('/')
    return dict(router=router, hub=hub, online=_router_online(router),
                api_password=_mikrotik_password(router) if router.vendor == 'mikrotik' else '',
                private_key=secretbox.decrypt(router.private_key_enc), config=Config,
                login_html=base + url_for('mikrotik_login_file', token=site.portal_token),
                portal_host=urlparse(base).hostname,
                block_tethering=db.session.get(Tenant, router.tenant_id).block_tethering)


@app.route('/routers/<int:router_id>/toggle', methods=['POST'])
@login_required
@role_required('admin')
def toggle_router(router_id):
    _check_csrf()
    router = owned_or_404(Router, router_id)
    router.is_active = not router.is_active
    if router.nas:
        router.nas.is_active = router.is_active
    db.session.commit()
    flash(tr('Router "{name}" enabled.', name=router.name) if router.is_active else
          tr('Router "{name}" disconnected from the VPN.', name=router.name), 'success')
    return redirect(url_for('routers'))


@app.route('/routers/<int:router_id>/delete', methods=['POST'])
@login_required
@role_required('admin')
def delete_router(router_id):
    _check_csrf()
    router = owned_or_404(Router, router_id)
    name = router.name
    if router.nas:
        db.session.delete(router.nas)
    db.session.delete(router)
    db.session.commit()
    flash(tr('Router "{name}" removed.', name=name), 'success')
    return redirect(url_for('routers'))


# MikroTik stats and control: SafeNet signs in to the router's API through the VPN with its own user, which the setup
# script makes. One worker reads every router each minute and keeps the answer for the dashboards.
MIKROTIK_USER = 'safenet'
MIKROTIK_FRESH_SECONDS = 300       # older stats aren't shown as "now"


def _mikrotik_password(router):
    if not router.api_password_enc:
        router.api_password_enc = secretbox.encrypt(secrets.token_hex(16))
        db.session.commit()
    return secretbox.decrypt(router.api_password_enc)


def _mikrotik_fetch(ip, password):
    """(data, error kind) of one router. No database here: it runs in threads."""
    try:
        with routeros.Api(ip, MIKROTIK_USER, password) as api:
            return routeros.read(api), None
    except routeros.RouterError as e:
        return None, e.kind
    except Exception:
        log.exception('mikrotik %s: reading failed', ip)
        return None, 'said'


def _mikrotik_keep(router, data, error):
    """Keep what the router said. The guests' names and phones stay on the router. Caller commits."""
    router.stats_error = error
    if data:
        router.stats = json.dumps({**{k: v for k, v in data.items() if k not in ('guests', 'blocked', 'ports', 'wifi')}, 'guests': len(data['guests'])})
        router.stats_at = datetime.utcnow()


def _mikrotik_sync():
    """Read every connected MikroTik that has SafeNet's user."""
    items = Router.query.filter(Router.vendor == 'mikrotik', Router.is_active.is_(True), Router.api_password_enc.isnot(None),
                                Router.last_handshake_at >= datetime.utcnow() - timedelta(minutes=5)).all()
    jobs = [(r.id, r.tunnel_ip, secretbox.decrypt(r.api_password_enc)) for r in items]
    db.session.commit()                      # no transaction open while the routers answer
    if not jobs:
        return 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(lambda j: _mikrotik_fetch(j[1], j[2]), jobs))
    for (rid, *_), (data, error) in zip(jobs, answers):
        router = db.session.get(Router, rid)
        if router is not None:
            _mikrotik_keep(router, data, error)
    db.session.commit()
    return sum(1 for data, _ in answers if data)


def _mikrotik_loop():
    while True:
        time.sleep(60)
        try:
            with app.app_context(), _only_worker('safenet_mikrotik') as mine:
                if mine:
                    _mikrotik_sync()
        except Exception:
            log.exception('mikrotik sync failed')


def _mikrotik_card(router, now=None):
    """A router for the dashboards (web and app), from what's kept: no waiting for the router."""
    now = now or datetime.utcnow()
    fresh = bool(router.stats_at and (now - router.stats_at).total_seconds() < MIKROTIK_FRESH_SECONDS)
    return {'id': router.id, 'name': router.name, 'site_id': router.site_id,
            'state': _device_state(router.last_handshake_at, now) if router.is_active else 'offline',
            'last': router.last_handshake_at, 'stats_at': router.stats_at, 'fresh': fresh,
            'setup': router.stats_at is None or (not fresh and router.stats_error in ('login', 'refused')),     # SafeNet's user isn't on the router (yet)
            'stats': json.loads(router.stats) if router.stats and fresh else None}


def _mikrotik_cards(tid, site):
    items = _site_filters(tid, site)['devices'](Router.query.filter_by(tenant_id=tid, vendor='mikrotik')).order_by(Router.name)
    now = datetime.utcnow()
    return [_mikrotik_card(r, now) for r in items]


def _mikrotik_why(kind, router):
    """What to do about a router SafeNet can't read, in words."""
    if not router.is_active:
        return tr('This router is disabled in SafeNet. Enable it on the Routers page.')
    if not _router_online(router):
        return tr('The router is not connected to SafeNet now. Check its power and internet.')
    if router.stats_at is None or kind in ('login', 'refused'):
        return tr('Stats and control are not turned on for this router yet. A few lines must be pasted into it once.')
    return tr('The router is connected but did not answer in time. Try again in a minute.')


def _mikrotik_or_404(router_id):
    router = owned_or_404(Router, router_id)
    if router.vendor != 'mikrotik' or (current_user.site_id and not current_user.is_superadmin and current_user.site_id != router.site_id):
        abort(404)
    return router


def _mikrotik_read(router):
    """What the router says now (the web page and the app): (data or None, why not)."""
    if not (router.is_active and _router_online(router)):
        return None, _mikrotik_why('unreachable', router)
    ip, password = router.tunnel_ip, _mikrotik_password(router)
    db.session.commit()
    data, error = _mikrotik_fetch(ip, password)
    _mikrotik_keep(router, data, error)
    db.session.commit()
    if not data:
        return None, _mikrotik_why(error, router)
    codes = {v.code: v for v in Voucher.query.filter(Voucher.tenant_id == router.tenant_id, Voucher.code.in_([g['user'] for g in data['guests']] or ['-']))}
    for g in data['guests']:
        g['voucher'] = g['user'] in codes
        g['state'] = codes[g['user']].state if g['user'] in codes else ''
    return data, None


def _mikrotik_do(router, form):
    """One change on the router (the web page and the app): ('success' or 'danger', message)."""
    action = form.get('action')
    mac = (_mac_norm(form.get('mac') or '') or '').upper()
    if action in ('kick', 'block', 'unblock') and not mac:
        return 'danger', tr('Enter a phone MAC address, like 8e:4a:3b:ef:71:6c.')
    name = (form.get('name') or '').strip()
    if action == 'wifi' and not 1 <= len(name.encode()) <= 32:
        return 'danger', tr('The Wi-Fi name must be 1 to 32 characters.')
    if action not in ('reboot', 'kick', 'block', 'unblock', 'wifi'):
        abort(400)
    if not (router.is_active and _router_online(router)):
        return 'danger', _mikrotik_why('unreachable', router)
    ip, password = router.tunnel_ip, _mikrotik_password(router)
    db.session.commit()
    try:
        with routeros.Api(ip, MIKROTIK_USER, password) as api:
            if action == 'reboot':
                routeros.reboot(api)
                done = tr('Restarting the router. Guests are back online in about 2 minutes.')
            elif action == 'kick':
                done = tr('{mac} is logged out.', mac=mac) if routeros.kick(api, mac) else tr('{mac} was not logged in.', mac=mac)
            elif action == 'block':
                routeros.block(api, mac, re.sub(r'[^\w\-@# ]', '', name, flags=re.ASCII)[:60].strip())
                done = tr('{mac} is blocked on this router.', mac=mac)
            elif action == 'unblock':
                routeros.unblock(api, mac)
                done = tr('{mac} can join again.', mac=mac)
            else:
                net = next((n for n in routeros.read(api)['wifi'] if n['iface'] == form.get('iface')), None)
                if net is None:
                    abort(404)
                routeros.set_wifi(api, net, name, bool(form.get('enable')))
                done = tr('Wi-Fi saved. Phones on it join again by themselves.') if form.get('enable') else tr('Wi-Fi {name} is off.', name=name)
    except routeros.RouterError as e:
        if e.kind != 'said':
            return 'danger', _mikrotik_why(e.kind, router)
        return 'danger', tr('The router did not do it: {error}', error=str(e)[:150])
    log.info('mikrotik %s: %s %s by %s', router.id, action, mac or name, current_user.username)
    return 'success', done


@app.route('/routers/<int:router_id>/manage')
@login_required
@role_required('admin')
def router_manage(router_id):
    """A MikroTik's stats, read now, and its controls."""
    router = _mikrotik_or_404(router_id)
    data, error = _mikrotik_read(router)
    return render_template('routers/manage.html', router=router, data=data, error=error, card=_mikrotik_card(router),
                           api_password=_mikrotik_password(router), config=Config)


@app.route('/routers/<int:router_id>/manage', methods=['POST'])
@login_required
@role_required('admin')
def router_action(router_id):
    _check_csrf()
    router = _mikrotik_or_404(router_id)
    category, message = _mikrotik_do(router, request.form)
    flash(message, category)
    return redirect(url_for('routers') if request.form.get('action') == 'reboot' and category == 'success' else url_for('router_manage', router_id=router.id))


# ---------------------------------------------------------------------------
# Subscription billing (tenants pay the platform)
# ---------------------------------------------------------------------------
BILLING_MONTHS = (1, 3, 6, 12)
DAYS_PER_MONTH = 30


def refresh_service_until(tenant):
    """Guests keep service until the trial / paid period ends, plus the grace days."""
    end = tenant.paid_until or (tenant.trial_ends_at if tenant.status == 'trial' else None)
    tenant.service_until = end + timedelta(days=Config.BILLING_GRACE_DAYS) if end else None


def billing_state(tenant, now=None):
    """{'state': trial|active|grace|expired|suspended|complimentary, 'end', 'days_left', 'service_until'}"""
    now = now or datetime.utcnow()
    end = tenant.paid_until or (tenant.trial_ends_at if tenant.status == 'trial' else None)
    if tenant.status == 'suspended':
        state = 'suspended'
    elif end is None:
        state = 'complimentary' if tenant.status == 'active' else 'trial'
    elif now < end:
        state = 'active' if tenant.paid_until else 'trial'
    elif tenant.service_until and now < tenant.service_until:
        state = 'grace'
    else:
        state = 'expired'
    days_left = max(0, math.ceil((end - now).total_seconds() / 86400)) if end else None
    return {'state': state, 'end': end, 'days_left': days_left, 'service_until': tenant.service_until,
            'plan': tenant.billing_plan}


def extend_subscription(tenant, months, plan=None):
    """Add paid months after today or the current paid period, whichever is later. Caller commits."""
    now = datetime.utcnow()
    start = max(now, tenant.paid_until or now)
    tenant.paid_until = start + timedelta(days=DAYS_PER_MONTH * months)
    tenant.status = 'active'
    tenant.billing_notice = None
    if plan:
        tenant.billing_plan_id = plan.id
    refresh_service_until(tenant)
    return start, tenant.paid_until


def _plan_limit_reached(tenant, kind):
    plan = tenant.billing_plan
    limit = getattr(plan, f'max_{kind}', None) if plan else None
    if limit is None:
        return False
    model = {'routers': Router, 'gateways': Gateway, 'customers': RadUser, 'staff': Admin, 'sites': Site}[kind]
    query = model.query.filter_by(tenant_id=tenant.id)
    if kind == 'staff':
        query = query.filter(Admin.role != 'viewer')      # partners only look
    return query.count() >= limit


def _unbilled_sms(tid):
    """(SMS count, amount, charge ids) of guest SMS waiting for the tenant's next SafeNet bill (own-account tenants)."""
    rows = SmsCharge.query.filter(SmsCharge.tenant_id == tid, SmsCharge.method == 'bill',
                                  SmsCharge.subscription_payment_id.is_(None)).all()
    return sum(r.parts for r in rows), sum((r.amount for r in rows), Decimal(0)), [r.id for r in rows]


def _release_sms(sp):
    """A bill that wasn't paid gives its SMS back to the next one."""
    SmsCharge.query.filter_by(subscription_payment_id=sp.id).update({'subscription_payment_id': None}, synchronize_session=False)


def _fulfil_subscription(sp):
    if sp.status == 'paid':
        return
    sp.period_start, sp.period_end = extend_subscription(sp.tenant, sp.months, sp.billing_plan)
    sp.status, sp.paid_at = 'paid', datetime.utcnow()
    owner = Admin.query.filter_by(tenant_id=sp.tenant_id, role='owner').first()
    notify(sp.tenant_id, 'billing', {'en': ('SafeNet plan renewed', f'{sp.currency} {sp.amount:,.0f} received. Paid until {sp.period_end:%d %b %Y}.'),
                                     'sw': ('Kifurushi cha SafeNet kimelipiwa', f'{sp.currency} {sp.amount:,.0f} imepokelewa. Hadi {sp.period_end:%d %b %Y}.')},
           link='billing')
    if owner:
        send_mail(owner.email, 'SafeNet subscription renewed',
                  f'Thank you! We received {sp.currency} {sp.amount:,.0f} for {sp.months} month(s) of '
                  f'{sp.plan_name or "SafeNet"}.\nYour service is paid until {sp.period_end:%d %b %Y}.\nReference: {sp.reference}\n')
    if sp.phone:
        send_sms_async(sp.phone, f'SafeNet: we received {sp.currency} {sp.amount:,.0f}'
                                 f'{f" ({sp.balance_amount:,.0f} from your balance)" if sp.balance_amount else ""}. '
                                 f'Your service is paid until {sp.period_end:%d %b %Y}. Ref {sp.reference}. Asante!', sp.reference)
    agents.tell_profit(sp)


def _refresh_subscription(reference, force=False):
    sp = SubscriptionPayment.query.filter_by(reference=reference).with_for_update().populate_existing().first()
    if not sp:
        db.session.rollback()
        return None
    now = datetime.utcnow()
    if sp.status == 'pending' and sp.method in paylib.PROVIDERS and (
            force or not sp.checked_at or (now - sp.checked_at).total_seconds() >= 3):
        sp.checked_at = now
        try:
            result = paylib.check(_platform_account(sp.method), reference, sp.provider_id)
        except paylib.PaymentError as e:
            log.warning('%s query %s failed: %s', sp.method, reference, e)
            result = {'state': None}
        if result['state']:
            sp.provider_status = result.get('provider_status') or sp.provider_status
            sp.channel = result.get('channel') or sp.channel
            sp.message = (result.get('message') or sp.message or '')[:255] or None
            if result['state'] == 'paid':
                collected = result.get('amount')
                if collected is not None and collected < sp.pushed:
                    sp.status, sp.message = 'review', f'Collected {collected}, expected {sp.pushed}'
                    notify(sp.tenant_id, 'billing', {
                        'en': ('SafeNet plan payment to check', f'{sp.currency} {collected:,.0f} came in of {sp.pushed:,.0f}. '
                                                                f'SafeNet will check it. Ref {sp.reference}'),
                        'sw': ('Malipo ya kifurushi yanaangaliwa', f'{sp.currency} {collected:,.0f} yameingia kati ya {sp.pushed:,.0f}. '
                                                                    f'SafeNet itayaangalia. Kumb. {sp.reference}')}, link='billing')
                else:
                    _fulfil_subscription(sp)
            elif result['state'] == 'failed':
                sp.status = 'failed'
                _release_sms(sp)
                why = f" {sp.message.rstrip('.')}." if sp.message else ''
                notify(sp.tenant_id, 'billing', {
                    'en': ('SafeNet plan payment failed', f'{sp.currency} {sp.pushed:,.0f} was not paid.{why} Try again from SafeNet plan.'),
                    'sw': ('Malipo ya kifurushi hayakukamilika', f'{sp.currency} {sp.pushed:,.0f} hayakulipwa.{why} Jaribu tena kwenye Kifurushi cha SafeNet.')},
                       link='billing')
    db.session.commit()
    return sp


@app.route('/billing')
@login_required
def billing():
    tenant = current_tenant()
    sms_due = _unbilled_sms(tenant.id)
    plans = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.sort_order, BillingPlan.price).all()
    history = SubscriptionPayment.query.filter_by(tenant_id=tenant.id).order_by(SubscriptionPayment.id.desc()).limit(24).all()
    agent = agents.selling(tenant.agent)
    return render_template('billing.html', plans=plans, prices=agents.prices_for(plans + [tenant.billing_plan], agent), agent=agent, history=history, months=BILLING_MONTHS,
                           can_pay=current_user.has_role('owner'), grace=Config.BILLING_GRACE_DAYS,
                           payments_ready=paylib.is_ready(_platform_account()), state=billing_state(tenant),
                           default_phone=tenant.phone or '', sms_due=sms_due, sms_price=Config.SMS_PRICE,
                           pay_fee_percent=('{:g}'.format(Config.SNIPPE_FEE_PERCENT)
                                            if _platform_account().provider == 'snippe' and Config.SNIPPE_FEE_PERCENT > 0 else None),
                           balance=max(tenant_balance(tenant.id)[0], Decimal(0)))


BILLING_MIN_PUSH = Decimal(1000)      # the smallest part asked by mobile money when the balance pays the rest


@app.route('/billing/pay', methods=['POST'])
@login_required
@role_required('owner')
def billing_pay():
    _check_csrf()
    tenant = current_tenant()
    plan = BillingPlan.query.filter_by(id=request.form.get('plan_id', type=int), is_active=True).first()
    months = request.form.get('months', type=int)
    phone = _normalize_tz_phone(request.form.get('phone', ''))
    if not plan or months not in BILLING_MONTHS:
        flash(tr('Choose a plan and a period.'), 'danger')
        return redirect(url_for('billing'))
    account = _platform_account()
    tenant = Tenant.query.filter_by(id=tenant.id).with_for_update().populate_existing().one()      # one payment at a time spends the balance
    sms_count, sms_amount, sms_ids = _unbilled_sms(tenant.id)
    agent = agents.selling(tenant.agent)
    price = agents.prices_for([plan], agent)[plan.id]            # the agent's price, if an agent brought this business
    total = price.amount_for(months) + sms_amount
    # the business's SafeNet Pay balance first, then a PIN prompt for what's left (never less than the provider takes)
    from_balance = Decimal(0)
    if request.form.get('use_balance'):
        from_balance = min(Decimal(int(max(tenant_balance(tenant.id)[0], Decimal(0)))), total)
        if 0 < total - from_balance < BILLING_MIN_PUSH:
            from_balance = max(total - BILLING_MIN_PUSH, Decimal(0))
    pushed = total - from_balance
    fee = _customer_fee(account, pushed) if pushed > 0 else Decimal(0)    # the provider's share, paid by the business
    if pushed > 0:
        problem = None if phone else tr('Enter a valid mobile money number, e.g. 0712 345 678.')
        problem = problem or check_network(phone, None, pushed + fee, networks=paylib.networks(account))
        if not problem and not paylib.is_ready(account):
            problem = tr('Online payment is not available right now. Please contact SafeNet.')
        if problem:
            db.session.rollback()
            flash(problem, 'danger')
            return redirect(url_for('billing'))
    sp = SubscriptionPayment(tenant_id=tenant.id, billing_plan_id=plan.id, plan_name=plan.name, months=months,
                             agent_id=agent.id if agent else None, agent_amount=price.profit_for(months),
                             amount=total, sms_amount=sms_amount, balance_amount=from_balance, fee_amount=fee, currency=plan.currency,
                             phone=phone or _normalize_tz_phone(tenant.phone or ''), method=account.provider if pushed > 0 else 'balance',
                             reference='SB' + secrets.token_hex(6).upper(), created_by_id=current_user.id)
    db.session.add(sp)
    db.session.flush()
    if sms_ids:                  # these SMS are on this bill (released again if it isn't paid)
        SmsCharge.query.filter(SmsCharge.id.in_(sms_ids)).update({'subscription_payment_id': sp.id}, synchronize_session=False)
    if pushed <= 0:              # the balance paid it all
        _fulfil_subscription(sp)
        db.session.commit()
        flash(tr('Paid {cur} {amount} from your balance. Your service is paid until {date}.', cur=sp.currency,
                 amount=f'{total:,.0f}', date=sp.period_end.strftime('%d %b %Y')), 'success')
        return redirect(url_for('billing'))
    db.session.commit()
    try:
        tx = paylib.start(account, sp.pushed, phone, sp.reference,
                          webhook_url=_link('snippe_webhook') if account.provider == 'snippe' else None,
                          payer=((db.session.get(Tenant, sp.tenant_id) or Tenant(name='SafeNet')).name, 'SafeNet plan'))
        sp.provider_id, sp.channel, sp.provider_status = tx['provider_id'], tx['channel'], tx['provider_status']
    except paylib.PaymentError as e:
        sp.status, sp.message = 'failed', e.detail
        _release_sms(sp)
    db.session.commit()
    if sp.status == 'failed':
        flash(tr("We couldn't send the payment request: {error}.", error=sp.message or tr('try again')), 'danger')
        return redirect(url_for('billing'))
    return redirect(url_for('billing_payment', reference=sp.reference))


@app.route('/billing/payments/<reference>')
@login_required
def billing_payment(reference):
    sp = SubscriptionPayment.query.filter_by(reference=reference, tenant_id=tenant_id()).first_or_404()
    return render_template('billing_payment.html', sp=sp)


@app.route('/billing/payments/<reference>/status')
@login_required
def billing_payment_status(reference):
    if not SubscriptionPayment.query.filter_by(reference=reference, tenant_id=tenant_id()).first():
        abort(404)
    sp = _refresh_subscription(reference)
    return jsonify(status=sp.status, message=sp.message or '',
                   paid_until=sp.period_end.strftime('%d %b %Y') if sp.period_end else None)


# ---------------------------------------------------------------------------
# Wallet: a business adds money to its SafeNet Pay balance by mobile money (for SMS and its plan)
# ---------------------------------------------------------------------------
DEPOSIT_MIN, DEPOSIT_MAX = 1000, 1_000_000


def _refresh_deposit(reference, force=False):
    """Check a pending deposit with its provider; credited once (the row is locked)."""
    d = WalletDeposit.query.filter_by(reference=reference).with_for_update().populate_existing().first()
    if not d:
        db.session.rollback()
        return None
    now = datetime.utcnow()
    if d.status == 'pending' and (force or not d.checked_at or (now - d.checked_at).total_seconds() >= (8 if d.method == 'snippe' else 3)):
        d.checked_at = now
        try:
            result = paylib.check(_platform_account(d.method), reference, d.provider_id)
        except paylib.PaymentError as e:
            log.warning('%s deposit query %s failed: %s', d.method, reference, e)
            result = {'state': None}
        if result.get('provider_id') and not d.provider_id:
            d.provider_id = str(result['provider_id'])[:64]
        if result['state'] is None and not d.provider_id and (now - d.created_at).total_seconds() > PAYMENT_UNKNOWN_MINUTES * 60:
            d.status, d.message = 'failed', 'The payment request did not reach the mobile-money network.'
        elif result['state']:
            d.provider_status = result.get('provider_status') or d.provider_status
            d.channel = result.get('channel') or d.channel
            d.message = (result.get('message') or '')[:255] or None
            if result['state'] == 'paid':
                collected = result.get('amount')
                if collected is not None and collected < d.pushed:
                    d.status, d.message = 'review', f'Collected {collected}, expected {d.pushed}'
                    notify(None, 'platform', ('Deposit to check', f'{d.reference}: {d.message}'), people=_superadmins())
                else:
                    d.status, d.paid_at = 'paid', now
                    db.session.flush()
                    if d.tenant_id is None:       # an agent's deposit: their earnings page shows it
                        db.session.commit()
                        return d
                    total = f'{d.currency} {tenant_balance(d.tenant_id)[0]:,.0f}'
                    notify(d.tenant_id, 'billing', {
                        'en': (f'Deposit received: {d.currency} {d.amount:,.0f}', f'Your balance is now {total}. Ref {d.reference}.'),
                        'sw': (f'Pesa imeingia: {d.currency} {d.amount:,.0f}', f'Salio lako sasa ni {total}. Kumb. {d.reference}.')}, link='earnings')
            elif result['state'] == 'failed':
                d.status = 'failed'
    db.session.commit()
    return d


@app.route('/wallet')
@login_required
@role_required('admin')
def wallet():
    tenant = current_tenant()
    if tenant.payment_mode != 'platform':
        flash(tr('SMS is added to your SafeNet bill, so you do not need to deposit.'), 'info')
        return redirect(url_for('earnings'))
    account = _platform_account()
    amount = request.args.get('amount', type=int) or 0
    return render_template('wallet.html', balance=tenant_balance(tenant.id)[0], unspent=unspent_deposits(tenant.id),
                           cur=tenant.currency or 'TZS', price=Config.SMS_PRICE, least=DEPOSIT_MIN, most=DEPOSIT_MAX,
                           amount=min(max(amount, DEPOSIT_MIN), DEPOSIT_MAX) if amount > 0 else '',
                           phone=portal_ui.local_phone(_normalize_tz_phone(tenant.phone or '')) if _normalize_tz_phone(tenant.phone or '') else '',
                           rate=float(Config.SNIPPE_FEE_PERCENT) if account.provider == 'snippe' else 0, ready=paylib.is_ready(account),
                           deposits=scoped(WalletDeposit).order_by(WalletDeposit.id.desc()).limit(50).all())


def _start_deposit(tenant, amount, phone, agent=None, least=DEPOSIT_MIN):
    """Check and send a deposit's PIN prompt (the web page and the app): (deposit or None, amount, what is wrong or None).
    With `agent` (and tenant None) the money goes to that agent's profit balance."""
    try:
        amount = int(str(amount or '').replace(',', '').strip())
    except ValueError:
        amount = 0
    phone = _normalize_tz_phone(str(phone or ''))
    account = _platform_account()
    fee = _customer_fee(account, Decimal(amount)) if amount > 0 else Decimal(0)
    who = f'agent:{agent.id}' if agent is not None else f'tenant:{tenant.id}'
    problem = None
    if not least <= amount <= DEPOSIT_MAX:
        problem = tr('Enter an amount from {least} to {most}.', least=f'{least:,}', most=f'{DEPOSIT_MAX:,}')
    elif not phone:
        problem = tr('Enter a valid mobile money number, e.g. 0712 345 678.')
    elif not paylib.is_ready(account):
        problem = tr('Online payment is not available right now. Please contact SafeNet.')
    else:
        problem = check_network(phone, None, Decimal(amount) + fee, networks=paylib.networks(account))
    if not problem and _rate_limited('deposit', who, 10, 60):
        problem = tr('Too many tries. Please wait a while and try again.')
    if problem:
        return None, amount, problem
    _rate_hit('deposit', who)
    d = WalletDeposit(tenant_id=tenant.id if tenant is not None else None, agent_id=agent.id if agent is not None else None,
                      amount=Decimal(amount), fee_amount=fee, currency=(tenant.currency if tenant is not None else None) or 'TZS',
                      phone=phone, method=account.provider, reference='DP' + secrets.token_hex(6).upper(), created_by_id=current_user.id)
    db.session.add(d)
    db.session.commit()
    try:
        tx = paylib.start(account, d.pushed, phone, d.reference,
                          webhook_url=_link('snippe_webhook') if account.provider == 'snippe' else None,
                          payer=((tenant.name if tenant is not None else agent.name), 'SafeNet deposit'))
        d.provider_id, d.channel, d.provider_status = tx['provider_id'], tx['channel'], tx['provider_status']
    except paylib.PaymentError as e:
        if not e.unsure:           # unsure: the PIN prompt may well have gone out, so it's checked until known
            d.status, d.message = 'failed', (e.detail or '')[:255]
    db.session.commit()
    if d.status == 'failed':
        return None, amount, tr("We couldn't send the payment request: {error}.", error=d.message or tr('try again'))
    return d, amount, None


@app.route('/wallet/deposit', methods=['POST'])
@login_required
@role_required('admin')
def wallet_deposit():
    _check_csrf()
    tenant = current_tenant()
    if tenant.payment_mode != 'platform':
        return redirect(url_for('wallet'))
    d, amount, problem = _start_deposit(tenant, request.form.get('amount'), request.form.get('phone'))
    if problem:
        flash(problem, 'danger')
        return redirect(url_for('wallet', amount=amount if amount > 0 else None))
    return redirect(url_for('wallet_payment', reference=d.reference))


@app.route('/wallet/payments/<reference>')
@login_required
@role_required('admin')
def wallet_payment(reference):
    return render_template('wallet_payment.html', d=scoped(WalletDeposit).filter_by(reference=reference).first_or_404())


@app.route('/wallet/payments/<reference>/status')
@login_required
@role_required('admin')
def wallet_payment_status(reference):
    d = scoped(WalletDeposit).filter_by(reference=reference).first_or_404()
    d = _refresh_deposit(d.reference)
    return jsonify(status=d.status, message=d.message or '', balance=f'{d.currency} {tenant_balance(d.tenant_id)[0]:,.0f}')


def send_billing_reminders(now=None):
    """Email owners 3 days before their trial/subscription ends and when it has ended."""
    now = now or datetime.utcnow()
    sent = 0
    for tenant in Tenant.query.filter(Tenant.status.in_(('trial', 'active'))):
        state = billing_state(tenant, now)
        end = state['end']
        if not end:
            continue
        if state['state'] in ('grace', 'expired'):
            key, subject = f'exp:{end:%Y-%m-%d}', 'Your SafeNet subscription has ended'
            body = (f'Your SafeNet {"trial" if not tenant.paid_until else "subscription"} for {tenant.name} ended on '
                    f'{end:%d %b %Y}. Your Wi-Fi keeps working until {tenant.service_until:%d %b %Y}; renew before then '
                    f'at {_link("billing")} to avoid interruption.\n')
        elif end - now <= timedelta(days=3):
            key, subject = f'pre:{end:%Y-%m-%d}', 'Your SafeNet subscription ends soon'
            body = (f'Your SafeNet {"trial" if not tenant.paid_until else "subscription"} for {tenant.name} ends on '
                    f'{end:%d %b %Y}. Renew at {_link("billing")} to keep your Wi-Fi running.\n')
        else:
            continue
        if tenant.billing_notice == key:
            continue
        ended = key.startswith('exp:')
        notify(tenant.id, 'billing', {
            'en': ('Your SafeNet plan has ended' if ended else 'Your SafeNet plan ends soon',
                   f'Renew before {tenant.service_until:%d %b %Y} so your Wi-Fi keeps working.' if ended and tenant.service_until
                   else f'It ends on {end:%d %b %Y}. Renew to keep your Wi-Fi running.'),
            'sw': ('Kifurushi chako cha SafeNet kimeisha' if ended else 'Kifurushi chako cha SafeNet kinaisha karibuni',
                   f'Lipia kabla ya {tenant.service_until:%d %b %Y} ili Wi-Fi iendelee kufanya kazi.' if ended and tenant.service_until
                   else f'Kinaisha {end:%d %b %Y}. Lipia ili Wi-Fi iendelee.')}, link='billing')
        owner = Admin.query.filter_by(tenant_id=tenant.id, role='owner').first()
        if owner and send_mail(owner.email, subject, body):
            sent += 1
        send_sms_async(_normalize_tz_phone(tenant.phone or ''), f'SafeNet: {subject.replace("Your SafeNet", "your")}. '
                       f'Renew at {_link("billing")}')
        tenant.billing_notice = key
    db.session.commit()
    return sent


def _billing_reminder_loop():
    """Hourly; one gunicorn worker at a time (MariaDB named lock)."""
    while True:
        time.sleep(3600)
        with app.app_context():
            try:
                got = db.session.execute(text("SELECT GET_LOCK('safenet_billing', 0)")).scalar()
                if got:
                    try:
                        send_billing_reminders()
                    finally:
                        db.session.execute(text("SELECT RELEASE_LOCK('safenet_billing')"))
            except Exception:
                db.session.rollback()
                log.exception('billing reminders failed')


if Config.BILLING_REMINDERS and 'gunicorn' in os.path.basename(sys.argv[0]):
    threading.Thread(target=_billing_reminder_loop, daemon=True).start()


@app.route('/platform/billing', methods=['GET', 'POST'])
@login_required
@superadmin_required
def platform_billing():
    if request.method == 'POST':
        _check_csrf()
        plan = db.get_or_404(BillingPlan, request.form.get('id', type=int)) if request.form.get('id') else BillingPlan()
        try:
            plan.name = request.form['name'].strip()[:64]
            plan.description = (request.form.get('description') or '').strip()[:255] or None
            plan.price = Decimal(request.form['price'])
            yearly = (request.form.get('price_yearly') or '').strip()
            plan.price_yearly = Decimal(yearly) if yearly else None
            plan.max_routers = request.form.get('max_routers', type=int)
            plan.max_sites = request.form.get('max_sites', type=int)
            plan.max_customers = request.form.get('max_customers', type=int)
            plan.max_staff = request.form.get('max_staff', type=int)
            plan.sort_order = request.form.get('sort_order', type=int) or 0
            plan.is_active = bool(request.form.get('is_active'))
            if not plan.name or plan.price < 0 or (plan.price_yearly is not None and plan.price_yearly < 0):
                raise ValueError
        except (KeyError, ValueError, ArithmeticError):
            db.session.rollback()
            flash('Enter a name and a valid monthly price.', 'danger')
            return redirect(url_for('platform_billing'))
        db.session.add(plan)
        db.session.commit()
        flash(f'Billing plan "{plan.name}" saved.', 'success')
        return redirect(url_for('platform_billing'))
    plans = BillingPlan.query.order_by(BillingPlan.sort_order, BillingPlan.price).all()
    payments = SubscriptionPayment.query.order_by(SubscriptionPayment.id.desc()).limit(100).all()
    month_start = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    paid = SubscriptionPayment.query.filter_by(status='paid')
    total = lambda q: Decimal(str(q.with_entities(func.coalesce(func.sum(SubscriptionPayment.amount - SubscriptionPayment.agent_amount), 0)).scalar()))
    return render_template('platform/billing.html', plans=plans, payments=payments,
                           revenue_month=total(paid.filter(SubscriptionPayment.paid_at >= month_start)),
                           revenue_all=total(paid), payments_ready=paylib.is_ready(_platform_account()),
                           provider=platform_provider(), providers=paylib.PROVIDERS,
                           provider_ready={p: paylib.is_ready(_platform_account(p)) for p in paylib.PROVIDERS},
                           snippe_webhook_ready=bool(_platform_snippe_creds().webhook_key), fee_percent=Config.PLATFORM_FEE_PERCENT,
                           snippe_saved=bool(_setting_secret('snippe_api_key')), snippe_env=bool(Config.SNIPPE_API_KEY),
                           snippe_webhook_url=_link('snippe_webhook'),
                           omada_admin_user=(db.session.get(PlatformSetting, 'omada_admin_user') or PlatformSetting()).value,
                           omada_ac_app=bool((db.session.get(PlatformSetting, 'omada_ac_client_id') or PlatformSetting()).value),
                           omada_hosted=_omada_hosted_available(),
                           knobs=[(key, label, getattr(Config, key), _KNOB_DEFAULTS[key], kind is float)
                                  for key, label, kind, _lo, _hi in PLATFORM_KNOBS],
                           network_minimums=[(key, info['name'], paylib.network_minimum(key), paylib.NETWORK_MIN_DEFAULTS.get(key, 0),
                                              key in Config.NETWORK_MIN_SAVED) for key, info in portal_ui.NETWORKS.items()],
                           switches={'CLICKPESA_PAYOUTS': "Off: businesses can't choose Lipa Namba, and payouts go through Snippe only."})


@app.route('/platform/payment-provider', methods=['POST'])
@login_required
@superadmin_required
def platform_payment_provider():
    """Switch the provider SafeNet Pay uses for new payments (payments already started keep theirs)."""
    _check_csrf()
    provider = request.form.get('provider')
    if provider not in paylib.PROVIDERS:
        abort(400)
    if not paylib.is_ready(_platform_account(provider)):
        flash(f'Add the {paylib.PROVIDERS[provider]} keys to the server first.', 'danger')
        return redirect(url_for('platform_billing'))
    row = db.session.get(PlatformSetting, 'payment_provider') or PlatformSetting(key='payment_provider')
    row.value = provider
    db.session.add(row)
    db.session.commit()
    log.info('SafeNet Pay provider switched to %s by %s', provider, current_user.username)
    flash(f'SafeNet Pay now uses {paylib.PROVIDERS[provider]} for new payments.', 'success')
    return redirect(url_for('platform_billing'))


@app.route('/platform/settings', methods=['POST'])
@login_required
@superadmin_required
def platform_settings_save():
    """Trial length, SafeNet Pay fee, SMS price, minimum withdrawal and grace days."""
    _check_csrf()
    values = {}
    for key, label, kind, lo, hi in PLATFORM_KNOBS:
        if key not in request.form:          # not on the form that was sent: keep it
            continue
        raw = (request.form.get(key) or '').strip().replace(',', '')
        try:
            value = kind(raw)
        except ValueError:
            flash(f'{label}: enter a number.', 'danger')
            return redirect(url_for('platform_billing') + '#platform-settings')
        if not lo <= value <= hi:
            flash(f'{label}: between {lo:,} and {hi:,}.', 'danger')
            return redirect(url_for('platform_billing') + '#platform-settings')
        values[key] = value
    for key, value in values.items():
        row = db.session.get(PlatformSetting, f'cfg:{key}') or PlatformSetting(key=f'cfg:{key}')
        row.value = f'{value:g}' if isinstance(value, float) else str(value)
        db.session.add(row)
    db.session.commit()
    _apply_platform_settings(force=True)
    flash('Platform settings saved. New trials, fees and SMS use them from now on.', 'success')
    return redirect(url_for('platform_billing') + '#platform-settings')


@app.route('/platform/network-minimums', methods=['POST'])
@login_required
@superadmin_required
def platform_network_minimums():
    """Smallest payment each mobile-money network accepts (Yas: TZS 1,000). Cheaper packages can't pick that network."""
    _check_csrf()
    back = redirect(url_for('platform_billing') + '#network-minimums')
    values = {}
    for key, info in portal_ui.NETWORKS.items():
        raw = (request.form.get(f'min_{key}') or '').strip().replace(',', '')
        if raw == '':
            values[key] = None                  # empty: back to the built-in minimum
            continue
        if not raw.isdigit() or int(raw) > NETWORK_MIN_MAX:
            flash(f"{info['name']}: enter a whole amount from 0 to {NETWORK_MIN_MAX:,}.", 'danger')
            return back
        values[key] = int(raw)
    for key, value in values.items():
        row = db.session.get(PlatformSetting, f'netmin:{key}')
        if value is None:
            if row:
                db.session.delete(row)
            continue
        row = row or PlatformSetting(key=f'netmin:{key}')
        row.value = str(value)
        db.session.add(row)
    db.session.commit()
    _apply_platform_settings(force=True)
    log.info('Network minimums set to %s by %s', values, current_user.username)
    flash('Minimum payments saved. Login pages and the app use them from now on.', 'success')
    return back


@app.route('/platform/omada-admin', methods=['POST'])
@login_required
@superadmin_required
def platform_omada_admin():
    """Controller administrator access (authorization code mode) so businesses can get their own Omada login."""
    _check_csrf()
    back = redirect(url_for('platform_billing') + '#omada-admin')
    if request.form.get('action') == 'remove':
        for key in ('omada_admin_user', 'omada_admin_password', 'omada_ac_client_id', 'omada_ac_client_secret'):
            row = db.session.get(PlatformSetting, key)
            if row:
                db.session.delete(row)
        db.session.commit()
        _openapi_clients.clear()
        flash('Controller administrator access removed.', 'success')
        return back
    fields = {'omada_admin_user': (request.form.get('username') or '').strip()[:128],
              'omada_admin_password': request.form.get('password') or '',
              'omada_ac_client_id': (request.form.get('client_id') or '').strip()[:128],
              'omada_ac_client_secret': (request.form.get('client_secret') or '').strip()}
    for key, value in fields.items():
        if not value:
            continue                       # empty: keep what's saved
        row = db.session.get(PlatformSetting, key) or PlatformSetting(key=key)
        row.value = secretbox.encrypt(value) if key in ('omada_admin_password', 'omada_ac_client_secret') else value
        db.session.add(row)
    db.session.flush()
    _openapi_clients.clear()
    api = _openapi_admin()
    if api is None:
        db.session.rollback()
        flash('Enter the controller administrator username and password.', 'danger')
        return back
    try:
        api.ensure_business_role()         # signs in and checks it may manage roles and users
    except omada.OmadaError as e:
        db.session.rollback()
        _openapi_clients.clear()
        flash(safetext.clean(f'The controller refused the administrator access: {e}'), 'danger')
        return back
    db.session.commit()
    flash('Controller administrator access works. Businesses can now create their own Omada login (Sites page).', 'success')
    return back


@app.route('/platform/billing/snippe', methods=['POST'])
@login_required
@superadmin_required
def platform_snippe_keys():
    """Save SafeNet's Snippe keys (encrypted) after Snippe accepts them, and use Snippe for SafeNet Pay."""
    _check_csrf()
    if request.form.get('action') == 'remove':
        for key in ('snippe_api_key', 'snippe_webhook_key'):
            row = db.session.get(PlatformSetting, key)
            if row:
                db.session.delete(row)
        db.session.commit()
        flash('Saved Snippe keys removed.', 'success')
        return redirect(url_for('platform_billing'))
    api_key = (request.form.get('api_key') or '').strip()
    webhook_key = (request.form.get('webhook_key') or '').strip()
    if api_key and not re.fullmatch(r'snp_[A-Za-z0-9]{16,200}', api_key):
        flash('That does not look like a Snippe API key (it starts with snp_).', 'danger')
        return redirect(url_for('platform_billing'))
    creds = snippe.Credentials(api_key or _platform_snippe_creds().api_key, webhook_key or _platform_snippe_creds().webhook_key)
    if not creds.api_key:
        flash('Paste the Snippe API key.', 'danger')
        return redirect(url_for('platform_billing'))
    try:
        snippe.test_credentials(creds)
    except snippe.SnippeError as e:
        flash(f'Snippe rejected the key: {e}', 'danger')
        return redirect(url_for('platform_billing'))
    for key, value in (('snippe_api_key', api_key), ('snippe_webhook_key', webhook_key)):
        if value:
            row = db.session.get(PlatformSetting, key) or PlatformSetting(key=key)
            row.value = secretbox.encrypt(value)
            db.session.add(row)
    if request.form.get('use') == '1':
        row = db.session.get(PlatformSetting, 'payment_provider') or PlatformSetting(key='payment_provider')
        row.value = 'snippe'
        db.session.add(row)
    db.session.commit()
    flash('Snippe accepted the key. ' + ('SafeNet Pay now collects with Snippe, and payouts to mobile money and banks '
                                        'go through Snippe.' if request.form.get('use') == '1' else 'Key saved.'), 'success')
    return redirect(url_for('platform_billing'))


def _shape(value, depth=0):
    """The field names of a provider's message, with no values (no names or numbers kept)."""
    if isinstance(value, dict) and depth < 4:
        return {k: _shape(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, list):
        return [_shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def _remember_fields(key, message):
    """Keep the latest message's field names (Platform: /platform/provider-fields), to see what a provider sends."""
    try:
        text = json.dumps(_shape(message), separators=(',', ':'))[:255]
        row = db.session.get(PlatformSetting, key) or PlatformSetting(key=key)
        row.value = text
        db.session.add(row)
    except Exception:
        log.exception('remembering %s failed', key)


# ---------------------------------------------------------------------------
# The SafeNet Android app, offered on the Wi-Fi login pages. The platform admin uploads the .apk
# (/platform/app); it is kept outside the code (APP_FILES_DIR, a Docker volume) so deploys keep it.
# ---------------------------------------------------------------------------
APP_FILES_DIR = os.environ.get('APP_FILES_DIR') or os.path.join(app.instance_path, 'app_files')
push.folder = APP_FILES_DIR          # Firebase files for push notifications (Platform: Notifications)
ANDROID_APK = 'safenet.apk'
ANDROID_APK_MAX = 200 * 1024 * 1024


def _android_apk_info():
    """{'size', 'at', 'version'} of the uploaded Android app, or None."""
    path = os.path.join(APP_FILES_DIR, ANDROID_APK)
    if not os.path.isfile(path):
        return None
    meta = {}
    try:
        with open(path + '.json') as f:
            meta = json.load(f)
    except (OSError, ValueError):
        pass
    st = os.stat(path)
    return {'size': st.st_size, 'at': datetime.utcfromtimestamp(st.st_mtime), 'version': meta.get('version') or ''}


def _is_android():
    return 'android' in (request.user_agent.string or '').lower()


def _android_app_link():
    """The app link for the login pages: Google Play (people get updates there), or the uploaded .apk when no Play
    link is set (absolute: Ruijie and router-hosted pages are not on our site)."""
    return Config.PLAY_STORE_URL or _android_apk_link()


def _android_apk_link():
    """Download link of the uploaded .apk (gateway boxes still fetch it), or None."""
    info = _android_apk_info()
    return _link('android_app', v=int(info['at'].timestamp())) if info else None


@app.route('/app/android')
def android_app():
    info = _android_apk_info()
    if info is None:
        abort(404)
    name = f"SafeNet-{info['version']}.apk" if info['version'] else 'SafeNet.apk'
    resp = send_file(os.path.join(APP_FILES_DIR, ANDROID_APK), mimetype='application/vnd.android.package-archive',
                     as_attachment=True, download_name=name, conditional=True, max_age=300)
    return resp


@app.route('/platform/app', methods=['GET', 'POST'])
@login_required
@superadmin_required
def platform_app():
    """Upload the Android app the Wi-Fi login pages offer."""
    if request.method == 'POST':
        f = request.files.get('apk')
        version = re.sub(r'[^0-9A-Za-z.+_-]', '', request.form.get('version', ''))[:32]
        if f is None or not f.filename.lower().endswith('.apk'):
            flash('Choose the .apk file.', 'danger')
            return redirect(url_for('platform_app'))
        os.makedirs(APP_FILES_DIR, exist_ok=True)
        tmp = os.path.join(APP_FILES_DIR, ANDROID_APK + '.part')
        f.save(tmp)
        with open(tmp, 'rb') as fh:
            magic = fh.read(4)
        size = os.path.getsize(tmp)
        if magic != b'PK\x03\x04' or size > ANDROID_APK_MAX:
            os.remove(tmp)
            flash('That is not an Android app (.apk).', 'danger')
            return redirect(url_for('platform_app'))
        os.replace(tmp, os.path.join(APP_FILES_DIR, ANDROID_APK))
        with open(os.path.join(APP_FILES_DIR, ANDROID_APK + '.json'), 'w') as fh:
            json.dump({'version': version}, fh)
        flash(f'Android app uploaded ({size / 1048576:.1f} MB). The Wi-Fi login pages offer it on Android phones now.', 'success')
        return redirect(url_for('platform_app'))
    return render_template('platform/app.html', info=_android_apk_info(), link=_android_apk_link(), play=Config.PLAY_STORE_URL)


@app.route('/platform/provider-fields')
@login_required
@superadmin_required
def platform_provider_fields():
    """What Snippe sends: the field names of its latest webhook (no values)."""
    def read(text):
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return text                  # cut at 255 characters: shown as it is
    rows = PlatformSetting.query.filter(PlatformSetting.key.like('%:webhook_fields')).all()
    return jsonify({r.key: {'fields': read(r.value), 'at': _iso(r.updated_at)} for r in rows})


@app.route('/webhooks/snippe', methods=['POST'])
def snippe_webhook():
    """Snippe payment.completed / payment.failed / ... The signature is checked with the key of the
    account the payment was made with, and the payment is re-checked with Snippe before anything is granted."""
    raw = request.get_data(cache=False)
    try:
        event = json.loads(raw or b'{}')
    except ValueError:
        return jsonify(error='bad json'), 400
    ref = str(((event.get('data') or {}).get('reference')) or '')[:64]
    if not ref:
        return jsonify(received=True)
    payment = Payment.query.filter_by(provider='snippe', provider_id=ref).first()
    ours = str(((event.get('data') or {}).get('metadata') or {}).get('order_reference') or '')[:20]
    by_ours = False
    if payment is None and ours:            # its answer to our request was lost: the payment has no Snippe id yet
        payment = Payment.query.filter(Payment.provider == 'snippe', Payment.reference == ours, Payment.provider_id.is_(None)).first()
        by_ours = payment is not None
    sub = None if payment else SubscriptionPayment.query.filter_by(method='snippe', provider_id=ref).first()
    deposit = None
    if payment is None and sub is None:
        deposit = WalletDeposit.query.filter_by(method='snippe', provider_id=ref).first()
        if deposit is None and ours:
            deposit = WalletDeposit.query.filter(WalletDeposit.method == 'snippe', WalletDeposit.reference == ours,
                                                 WalletDeposit.provider_id.is_(None)).first()
    payout = None if payment or sub or deposit else Withdrawal.query.filter_by(payout_provider='snippe', payout_id=ref).first()
    own = None if payment or sub or deposit or payout else PlatformWithdrawal.query.filter_by(payout_id=ref).first()
    for_agent = None if payment or sub or deposit or payout or own else AgentWithdrawal.query.filter_by(payout_id=ref).first()
    if payment is None and sub is None and deposit is None and payout is None and own is None and for_agent is None:
        return jsonify(received=True)
    account = _payment_account(payment) if payment else _platform_account('snippe')
    if not snippe.verify_webhook(raw, request.headers.get('X-Webhook-Timestamp'), request.headers.get('X-Webhook-Signature'),
                                 account.creds.webhook_key):
        log.warning('snippe webhook for %s: bad or missing signature', ref)
        return jsonify(error='invalid signature'), 401
    if payment is not None:                 # signed by Snippe: the payer's name, if the event carries one
        data = event.get('data') or {}
        name = _real_payer_name(payment, paylib.payer_name(data))
        if name:
            payment.payer_name = name
            _name_customer(payment)
        _remember_fields('snippe:webhook_fields', event)
        if payment.status == 'failed' and str(event.get('type') or '').endswith('.completed'):
            payment.status = 'pending'      # completed after all: checked with Snippe just below, then settled
        db.session.commit()
    if by_ours:                             # signed by Snippe: now it's safe to tie the two together
        payment.provider_id = ref
        if payment.status == 'failed':
            payment.status = 'pending'
        db.session.commit()
    try:
        if payment:
            _refresh_payment(payment.reference, force=True)
        elif sub:
            _refresh_subscription(sub.reference, force=True)
        elif deposit:
            _refresh_deposit(deposit.reference, force=True)
        elif own:
            _refresh_platform_withdrawal(PlatformWithdrawal.query.filter_by(id=own.id).with_for_update().populate_existing().first())
            db.session.commit()
        elif for_agent:
            agents.refresh_withdrawal(AgentWithdrawal.query.filter_by(id=for_agent.id).with_for_update().populate_existing().first())
            db.session.commit()
        else:
            w = Withdrawal.query.filter_by(id=payout.id).with_for_update().populate_existing().first()
            _refresh_withdrawal(w)
            db.session.commit()
    except Exception:
        db.session.rollback()
        log.exception('snippe webhook refresh %s failed', ref)
    return jsonify(received=True)


@app.route('/platform/notifications', methods=['GET', 'POST'])
@login_required
@superadmin_required
def platform_notifications():
    """Push notifications to the SafeNet app: the Firebase files, a test, and announcements to businesses."""
    if request.method == 'POST':
        _check_csrf()
        action = request.form.get('action')
        if action == 'upload':
            done = []
            for which in push.FILES:
                f = request.files.get(which)
                if f and f.filename:
                    try:
                        push.save(which, f.read(200_000))
                        done.append(which)
                    except push.PushError as e:
                        flash(str(e), 'danger')
            if done:
                flash('Saved: ' + ', '.join({'service': 'service account key', 'android': 'Android app', 'ios': 'iOS app'}[w] for w in done) + '.', 'success')
        elif action == 'remove' and request.form.get('which') in push.FILES:
            push.remove(request.form['which'])
            flash('Removed.', 'success')
        elif action == 'test':
            devices = PushDevice.query.filter_by(admin_id=current_user.id).all()
            if not devices:
                flash('Your account has no phone signed in to the SafeNet app yet (with notifications allowed).', 'warning')
            else:
                try:
                    results = [push.send(d.token, 'SafeNet test', 'Push notifications work.', {'kind': 'news'}) for d in devices]
                    flash(f'Sent to {results.count("ok")} of {len(devices)} phone(s).', 'success' if 'ok' in results else 'danger')
                except push.PushError as e:
                    flash(str(e), 'danger')
        elif action == 'announce':
            title = (request.form.get('title') or '').strip()[:140]
            body = (request.form.get('body') or '').strip()[:500]
            who = request.form.get('who')
            tid = request.form.get('tenant_id', type=int)
            if not title:
                flash('Write a title.', 'danger')
                return redirect(url_for('platform_notifications'))
            q = Admin.query.join(Tenant, Tenant.id == Admin.tenant_id).filter(Admin.is_active.is_(True), Tenant.status != 'suspended')
            if tid:
                q = q.filter(Admin.tenant_id == tid)
            if who == 'owners':
                q = q.filter(Admin.role == 'owner')
            people = q.all()
            count = notify(None, 'news', (title, body), people=people)
            db.session.commit()
            flash(f'Sent to {count} people (in their alerts list, and to the phones of those with the app).', 'success')
        return redirect(url_for('platform_notifications'))
    devices = dict(db.session.query(PushDevice.platform, func.count()).group_by(PushDevice.platform).all())
    news = (db.session.query(Notification.title, Notification.body, func.min(Notification.created_at), func.count())
            .filter(Notification.kind == 'news').group_by(Notification.title, Notification.body)
            .order_by(func.min(Notification.created_at).desc()).limit(10).all())
    return render_template('platform/notifications.html', st=push.status(), devices=devices, news=news,
                           tenants=Tenant.query.filter(Tenant.status != 'suspended').order_by(Tenant.name).all(),
                           mine=PushDevice.query.filter_by(admin_id=current_user.id).count(), kinds=PUSH_KIND_NAMES)


# Initialize database
@app.cli.command()
def init_db():
    """Initialize the database."""
    db.create_all()
    migrations.run()
    
    # Create default admin if not exists
    if not Admin.query.filter_by(username=Config.ADMIN_USERNAME).first():
        admin = Admin(
            username=Config.ADMIN_USERNAME,
            email=Config.ADMIN_EMAIL,
            tenant_id=migrations.default_tenant().id,
            role='owner',
            is_superadmin=True,
            email_verified_at=datetime.utcnow(),
        )
        admin.set_password(Config.ADMIN_PASSWORD)
        db.session.add(admin)
        db.session.commit()
        print(f'Admin user created: {Config.ADMIN_USERNAME}')
    
    print('Database initialized.')


@app.cli.command('create-admin')
@click.option('--username', '-u', prompt=True, help='Admin username')
@click.option('--password', '-p', prompt=True, hide_input=True, confirmation_prompt=True, help='Admin password')
@click.option('--email', '-e', prompt=True, help='Admin email')
@click.option('--force', is_flag=True, help='Update password/email if username already exists')
@click.option('--superadmin/--no-superadmin', default=True, help='Platform super-admin (default: yes)')
def create_admin(username, password, email, force, superadmin):
    """Create a platform admin in the default tenant (or reset password with --force)."""
    username = (username or '').strip()
    email = (email or '').strip()
    if not username or not password or not email:
        click.echo('username, password, and email are required', err=True)
        raise SystemExit(1)

    admin = Admin.query.filter_by(username=username).first()
    if admin and not force:
        click.echo(f'Admin "{username}" already exists. Use --force to update password/email.', err=True)
        raise SystemExit(1)

    if admin:
        admin.email = email
        admin.set_password(password)
        admin.is_active = True
        admin.email_verified_at = admin.email_verified_at or datetime.utcnow()
        db.session.commit()
        click.echo(f'Admin updated: {username}')
    else:
        # Email must be unique
        if Admin.query.filter_by(email=email).first():
            click.echo(f'Email "{email}" is already used by another admin.', err=True)
            raise SystemExit(1)
        admin = Admin(username=username, email=email, is_active=True, role='owner',
                      tenant_id=migrations.default_tenant().id, is_superadmin=superadmin,
                      email_verified_at=datetime.utcnow())
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        click.echo(f'Admin created: {username}')


@app.cli.command('billing-reminders')
def billing_reminders_command():
    """Send due trial/subscription reminder emails now."""
    click.echo(f'Sent {send_billing_reminders()} reminder(s).')


@app.cli.command('seed-users')
@click.option(
    '--file', '-f', 'path',
    type=click.Path(exists=True, dir_okay=False, readable=True),
    default=None,
    help='Path to a JSON file with users. If omitted, JSON is read from stdin.',
)
@click.option(
    '--update-password/--keep-password', default=True,
    help='Overwrite the password for users that already exist (default: update).',
)
@click.option(
    '--plan', default=None,
    help='Default plan name to assign to seeded users that do not specify "plan".',
)
@click.option('--tenant', 'tenant_slug', default=migrations.DEFAULT_TENANT_SLUG,
              help='Tenant (slug) that owns the users (default: the platform tenant).')
def seed_users(path, update_password, plan, tenant_slug):
    """Seed FreeRADIUS users from a JSON list.

    JSON format (stdin or --file):
        [
          {"username": "alice", "password": "s3cret"},
          {"username": "bob",   "password": "p@ss",  "plan": "Premium", "is_active": true}
        ]

    Examples (run inside the web container):
        docker compose exec -T web flask seed-users < users.json
        cat users.json | docker compose exec -T web flask seed-users
    """
    raw = open(path, 'r', encoding='utf-8').read() if path else sys.stdin.read()
    if not raw.strip():
        click.echo('No input received.', err=True)
        sys.exit(2)
    try:
        users = json.loads(raw)
    except json.JSONDecodeError as exc:
        click.echo(f'Invalid JSON: {exc}', err=True)
        sys.exit(2)
    if not isinstance(users, list):
        click.echo('Top-level JSON must be a list of user objects.', err=True)
        sys.exit(2)

    tenant = Tenant.query.filter_by(slug=tenant_slug).first()
    if not tenant:
        click.echo(f'Tenant "{tenant_slug}" not found.', err=True)
        sys.exit(2)

    created = updated = skipped = 0
    for idx, entry in enumerate(users, start=1):
        if not isinstance(entry, dict):
            click.echo(f'[{idx}] skipped: not an object', err=True)
            skipped += 1
            continue
        username = (entry.get('username') or '').strip()
        password = entry.get('password')
        if not username or not password:
            click.echo(f'[{idx}] skipped: missing username/password', err=True)
            skipped += 1
            continue
        is_active = bool(entry.get('is_active', True))
        plan_name = entry.get('plan', plan)

        plan_obj = None
        if plan_name:
            plan_obj = Plan.query.filter_by(tenant_id=tenant.id, name=plan_name).first()
            if not plan_obj:
                click.echo(
                    f'[{idx}] {username}: plan "{plan_name}" not found, '
                    'continuing without plan',
                    err=True,
                )

        user = RadUser.query.filter_by(username=username).first()
        if user is not None and user.tenant_id != tenant.id:
            click.echo(f'[{idx}] skipped: {username} belongs to another tenant', err=True)
            skipped += 1
            continue
        is_new = user is None
        if is_new:
            user = RadUser(username=username, is_active=is_active, tenant_id=tenant.id)
            if plan_obj is not None:
                user.plan_id = plan_obj.id
            db.session.add(user)
        else:
            user.is_active = is_active
            if plan_obj is not None:
                user.plan_id = plan_obj.id

        radcheck = RadCheck.query.filter_by(
            username=username, attribute='Cleartext-Password'
        ).first()
        if radcheck is None:
            db.session.add(RadCheck(
                username=username,
                attribute='Cleartext-Password',
                op=':=',
                value=password,
            ))
        elif update_password:
            radcheck.op = ':='
            radcheck.value = password

        if plan_obj is not None:
            existing = RadUserGroup.query.filter_by(
                username=username, groupname=plan_obj.group_name
            ).first()
            if existing is None:
                RadUserGroup.query.filter_by(username=username).delete()
                db.session.add(RadUserGroup(
                    username=username, groupname=plan_obj.group_name, priority=1
                ))

        if is_new:
            created += 1
        else:
            updated += 1

    db.session.commit()
    click.echo(
        f'Done. created={created} updated={updated} skipped={skipped} '
        f'total_input={len(users)}'
    )


# The mobile app's API (mobile_api.py)
import mobile_api  # noqa: E402
import mobile_more  # noqa: E402,F401  (more of its routes)
mobile_api.init(app, sys.modules[__name__])
agents.init(app, sys.modules[__name__])
import myprofile  # noqa: E402  (My profile: everyone's own login)
myprofile.init(sys.modules[__name__])


# Background jobs in the web server's workers (not in scripts, tests or `flask` commands)
if 'gunicorn' in os.path.basename(sys.argv[0] if sys.argv else ''):
    start_background_jobs()


if __name__ == '__main__':
    # Development only (production runs gunicorn); the debugger never listens on other machines
    app.run(host='127.0.0.1', port=5000, debug=os.getenv('FLASK_DEBUG') == '1')

