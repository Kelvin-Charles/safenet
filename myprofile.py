"""My profile: every signed-in person (business owner, staff, partner, agent, platform admin) manages their own login.

Username, language, password (needs the current one; signs out the other web sessions and the app), and email (needs the
password; changes only when the link sent to the new address is opened, and the old address is told). An agent also edits
their name and town; the phone their profit is paid to stays with SafeNet (Platform: Agents), like a business phone.
The mobile app uses the same rules through change_username / change_password / ask_email_change (mobile_more.py).
"""
import hashlib
import hmac
import re
from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, logout_user
from itsdangerous import BadSignature, SignatureExpired
from sqlalchemy import func

from i18n import tr
from models import Admin, db

bp = Blueprint('profile', __name__)
A = None                          # the app module (init)
USERNAME = re.compile(r'^[A-Za-z0-9._-]{3,64}$')
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
EMAIL_LINK_HOURS = 24
ENDPOINTS = {'profile.page', 'profile.confirm_email'}     # open to agents, partners and businesses whose plan ended


def init(app_module):
    global A
    A = app_module
    A.app.register_blueprint(bp)
    A.app.before_request(_old_password_signs_out)


def _key(admin):
    """Changes when the password changes, and says nothing about it."""
    return hashlib.sha256(f'session:{admin.password_hash}'.encode()).hexdigest()[:16]


def remember_password(admin):
    session['pwk'] = f'{admin.id}:{_key(admin)}'


def _old_password_signs_out():
    """A web session opened before the password was changed (on another phone or computer) is signed out."""
    if not current_user.is_authenticated or not session.get('_user_id'):
        return None                                   # the app signs in by token, and the token carries its own key
    want = f'{current_user.id}:{_key(current_user)}'
    have = session.get('pwk') or ''
    if not have.startswith(f'{current_user.id}:'):    # first visit since this check came, or a platform admin acting as an owner
        session['pwk'] = want
        return None
    if hmac.compare_digest(have, want):
        return None
    session.clear()
    logout_user()
    flash(tr('Your password was changed, so please log in again.'), 'info')
    return redirect(url_for('login'))


# --------------------------------------------------------------- rules shared with the app
def change_username(admin, wanted):
    """None when saved (or unchanged), else what is wrong."""
    wanted = (wanted or '').strip()
    if wanted == admin.username:
        return None
    if not USERNAME.match(wanted):
        return tr('Use letters, numbers, dots, hyphens and underscores only (at least 3).')
    if Admin.query.filter(func.lower(Admin.username) == wanted.lower(), Admin.id != admin.id).first():
        return tr('That username is taken.')
    admin.username = wanted
    db.session.commit()
    return None


def _password_wrong(admin, password):
    """Wrong current passwords count like failed logins, so this can't be used to guess."""
    key = f'profile:{admin.id}'
    if A._rate_limited('login', key, A.LOGIN_LIMITS[0][1], 15):
        return tr('Too many wrong passwords. Please wait 15 minutes and try again.')
    if not password or not admin.check_password(password):
        A._rate_hit('login', key)
        return tr('Your current password is not right.')
    return None


def change_password(admin, current, new, confirm=None):
    problem = _password_wrong(admin, current)
    if problem:
        return problem
    new = new or ''
    if len(new) < 8 or len(new) > 128:
        return tr('The new password needs at least 8 characters.')
    if confirm is not None and confirm != new:
        return tr('Passwords do not match.')
    if new == current:
        return tr('The new password is the same as the old one.')
    admin.set_password(new)
    db.session.commit()
    A.send_mail(admin.email, 'Your SafeNet password was changed',
                f'Hi {admin.username},\n\nThe password of your SafeNet account was changed just now. Other phones and computers '
                f'were signed out.\n\nIf you did not do this, reset your password now: {A._link("forgot_password")}\n')
    return None


def _email_tokens():
    return A._tokens('change-email')


def ask_email_change(admin, wanted, password):
    """Sends a link to the new address. (None, message) when sent, else (problem, None)."""
    wanted = (wanted or '').strip().lower()[:120]
    if not EMAIL.match(wanted):
        return tr('Enter a valid email address.'), None
    if wanted == (admin.email or '').lower():
        return tr('That is already your email.'), None
    problem = _password_wrong(admin, password)
    if problem:
        return problem, None
    if Admin.query.filter(func.lower(Admin.email) == wanted, Admin.id != admin.id).first():
        return tr('This email already has a SafeNet account.'), None
    if A._rate_limited('mail', f'to:{wanted}', 3, 60) or A._rate_limited('mail', f'profile:{admin.id}', 5, 60):
        return tr('Too many emails. Please try again in an hour.'), None
    A._rate_hit('mail', f'to:{wanted}', f'profile:{admin.id}')
    token = _email_tokens().dumps({'id': admin.id, 'old': admin.email, 'new': wanted})
    sent = A.send_mail(wanted, 'Confirm your new SafeNet email',
                       f'Hi {admin.username},\n\nOpen this link to use {wanted} for your SafeNet account '
                       f'(valid for {EMAIL_LINK_HOURS} hours):\n{A._link("profile.confirm_email", token=token)}\n\n'
                       f'If you did not ask for this, ignore this email.\n')
    if sent is False:
        return tr('The email could not be sent. Please try again later.'), None
    A.send_mail(admin.email, 'Your SafeNet email is changing',
                f'Hi {admin.username},\n\nSomeone signed in to your SafeNet account asked to change its email to {wanted}. '
                f'It changes only when the link sent there is opened.\n\nIf this was not you, change your password now.\n')
    return None, tr('We sent a link to {email}. Your email changes when you open it.', email=wanted)


@bp.route('/profile/email/<token>')
def confirm_email(token):
    try:
        data = _email_tokens().loads(token, max_age=EMAIL_LINK_HOURS * 3600)
    except SignatureExpired:
        flash(tr('That link has expired. Ask for a new one in My profile.'), 'warning')
        return redirect(url_for('profile.page') if current_user.is_authenticated else url_for('login'))
    except BadSignature:
        abort(404)
    admin = db.session.get(Admin, data.get('id'))
    if not admin or admin.email != data.get('old'):
        flash(tr('That link has already been used.'), 'warning')
        return redirect(url_for('login'))
    new = data.get('new') or ''
    if Admin.query.filter(func.lower(Admin.email) == new, Admin.id != admin.id).first():
        flash(tr('This email already has a SafeNet account.'), 'danger')
        return redirect(url_for('login'))
    admin.email, admin.email_verified_at = new, datetime.utcnow()
    if admin.is_agent and admin.agent:
        admin.agent.email = new                       # where the agent's notices go
    db.session.commit()
    flash(tr('Email changed to {email}.', email=new), 'success')
    return redirect(url_for('profile.page') if current_user.is_authenticated else url_for('login'))


# --------------------------------------------------------------- the page
@bp.route('/profile', methods=['GET', 'POST'])
@login_required
def page():
    me = current_user
    acting = bool(session.get('impersonator_id'))       # a platform admin inside a business: the owner's login is theirs
    errors, values = {}, {}
    if request.method == 'POST':
        A._check_csrf()
        if acting:
            flash(tr('You are acting as this owner. They change their own login.'), 'warning')
            return redirect(url_for('profile.page'))
        action = request.form.get('action')
        if action == 'details':
            values = {k: (request.form.get(k) or '').strip() for k in ('username', 'name', 'place')}
            problem = change_username(me, values['username'])
            if problem:
                errors['username'] = problem
            if me.is_agent and me.agent and not errors:
                name = re.sub(r'\s+', ' ', values['name'])[:100]
                if len(name) < 2:
                    errors['name'] = tr('Enter your name.')
                else:
                    me.agent.name, me.agent.place = name, re.sub(r'\s+', ' ', values['place'])[:120] or None
            if request.form.get('language') in A.i18n.LANGS:
                me.language = request.form['language']
            if not errors:
                db.session.commit()
                flash(tr('Profile saved.'), 'success')
                return redirect(url_for('profile.page'))
        elif action == 'password':
            problem = change_password(me, request.form.get('current'), request.form.get('new'), request.form.get('confirm'))
            if problem:
                errors['password'] = problem
            else:
                remember_password(me)                    # this browser stays signed in, the others don't
                flash(tr('Password changed. Other phones and computers were signed out.'), 'success')
                return redirect(url_for('profile.page'))
        elif action == 'email':
            values = {'email': (request.form.get('email') or '').strip()}
            problem, message = ask_email_change(me, values['email'], request.form.get('password'))
            if problem:
                errors['email'] = problem
            else:
                flash(message, 'info')
                return redirect(url_for('profile.page'))
        db.session.rollback()
    return render_template('profile.html', me=me, agent=me.agent if me.is_agent else None, errors=errors, values=values,
                           acting=acting, role=_role_name(me)), (400 if errors else 200)


def _role_name(me):
    if me.is_superadmin:
        return tr('Platform admin')
    if me.is_agent:
        return tr('Agent')
    return {'owner': tr('Owner'), 'admin': tr('Admin'), 'staff': tr('Staff'), 'viewer': tr('Partner (view only)')}.get(me.role, me.role)
