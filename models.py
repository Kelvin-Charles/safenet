from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
import bcrypt

db = SQLAlchemy()


class Tenant(db.Model):
    """A customer business (workspace) with its own users, routers and sales."""
    __tablename__ = 'tenants'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    slug = db.Column(db.String(64), unique=True, nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default='trial')  # trial, active, suspended
    trial_ends_at = db.Column(db.DateTime)
    phone = db.Column(db.String(20))
    # Guest-facing branding (splash page, printed vouchers)
    hotspot_name = db.Column(db.String(64))
    support_phone = db.Column(db.String(32))
    currency = db.Column(db.String(3), nullable=False, default='TZS')
    terms = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    agent_id = db.Column(db.Integer, db.ForeignKey('agents.id', ondelete='SET NULL'), index=True)   # who brought it: their plan prices apply
    agent = db.relationship('Agent', backref='tenants')
    agent_trial_extended_at = db.Column(db.DateTime)      # the agent gave its free trial more days (once)
    # Package sales: 'platform' = paid into the platform's ClickPesa, tenant withdraws
    # its balance; 'own' = paid straight into the tenant's ClickPesa account.
    payment_mode = db.Column(db.String(16), nullable=False, default='platform')
    clickpesa_client_id = db.Column(db.String(64))
    clickpesa_api_key_enc = db.Column(db.Text)        # secretbox-encrypted
    clickpesa_checksum_key_enc = db.Column(db.Text)   # secretbox-encrypted
    own_provider = db.Column(db.String(16), nullable=False, default='snippe', server_default='clickpesa')  # with payment_mode 'own'
    sms_to_guests = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())  # voucher code by SMS (charged per SMS)
    sms_changed_at = db.Column(db.DateTime)              # when the owner last switched SMS on or off
    # Owner notifications (all off until the owner turns them on; SMS ones cost like guest SMS)
    notify_phone = db.Column(db.String(16))              # 255XXXXXXXXX; empty = the business phone
    # The business phone (signup) gets the withdrawal codes, so a change waits for the platform admin's approval
    phone_pending = db.Column(db.String(20))
    phone_pending_at = db.Column(db.DateTime)
    notify_sale_sms = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    notify_daily_sms = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    notify_daily_email = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    summary_sent_on = db.Column(db.Date)                 # last day the daily summary went out
    # "Try free" button on the guest login page (marketing): SafeNet makes a free code for the phone and connects it
    guest_trial_minutes = db.Column(db.Integer, nullable=False, default=0, server_default='0')   # 0 = no button
    guest_trial_plan_id = db.Column(db.Integer, db.ForeignKey('plans.id', ondelete='SET NULL'))   # speed; none = no limit
    guest_trial_who = db.Column(db.String(8), nullable=False, default='new', server_default='new')       # new, all
    guest_trial_every = db.Column(db.String(8), nullable=False, default='once', server_default='once')   # once, day
    radius_secret = db.Column(db.String(60))            # RADIUS secret for the business's hotspot access points
    # The business's own login to SafeNet's Omada Controller (advanced users; only its sites)
    omada_login = db.Column(db.String(64))
    omada_user_id = db.Column(db.String(64))
    omada_password_enc = db.Column(db.Text)
    snippe_api_key_enc = db.Column(db.Text)           # secretbox-encrypted
    snippe_webhook_key_enc = db.Column(db.Text)       # secretbox-encrypted
    fee_percent = db.Column(db.Numeric(5, 2))         # platform fee; NULL = PLATFORM_FEE_PERCENT
    # Subscription: paid_until = end of the paid period; service_until = when its
    # guests lose service (end of trial or paid period + grace). NULL = no limit.
    billing_plan_id = db.Column(db.Integer, db.ForeignKey('billing_plans.id', ondelete='SET NULL'))
    paid_until = db.Column(db.DateTime)
    service_until = db.Column(db.DateTime)
    billing_notice = db.Column(db.String(32))          # last reminder sent, e.g. "pre:2026-10-01"
    # Captive portal look (see gateway/portal_ui.py); NULL = SafeNet defaults
    portal_color = db.Column(db.String(7))
    portal_style = db.Column(db.String(16))            # gradient, solid, light
    portal_title = db.Column(db.String(80))
    portal_message = db.Column(db.String(300))
    portal_language = db.Column(db.String(2))          # en, sw
    portal_show_voucher = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    portal_show_packages = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    portal_package_layout = db.Column(db.String(8))    # list (one under another) or grid (tiles); NULL = list
    portal_logo = db.deferred(db.Column(db.LargeBinary(length=16777215)))   # MEDIUMBLOB; loaded only when needed
    portal_logo_type = db.Column(db.String(32))
    portal_logo_at = db.Column(db.DateTime)
    # Drop traffic forwarded by a guest's own hotspot (TTL 63/127) at the gateway
    block_tethering = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())

    billing_plan = db.relationship('BillingPlan')

    @property
    def display_hotspot_name(self):
        return self.hotspot_name or self.name

    @property
    def trial_days_left(self):
        if self.status != 'trial' or not self.trial_ends_at:
            return None
        return max(0, (self.trial_ends_at - datetime.utcnow()).days + 1)

    def __repr__(self):
        return f'<Tenant {self.slug}>'


class Site(db.Model):
    """A place where a tenant sells internet (a shop, hostel, branch). Devices,
    packages and sales belong to a site so each place can be followed on its own."""
    __tablename__ = 'sites'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(64), nullable=False)
    location = db.Column(db.String(128))
    # TP-Link Omada: guests are sent to SafeNet's login page (/omada/<portal_token>) and
    # SafeNet tells the site's Omada Controller to let them online.
    portal_token = db.Column(db.String(24))                # unique index added by migrations
    omada_url = db.Column(db.String(255))              # e.g. https://203.0.113.5:8043
    omada_user = db.Column(db.String(64))              # hotspot operator
    omada_password_enc = db.Column(db.Text)            # secretbox
    omada_verify_tls = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    omada_hosted = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())  # SafeNet's own controller
    omada_site_id = db.Column(db.String(64))            # the site SafeNet created for it in its controller
    omada_ssid = db.Column(db.String(32))               # guest Wi-Fi name SafeNet created
    omada_device_password_enc = db.Column(db.Text)      # login the controller sets on adopted access points
    # WiFiDog access points (Ruijie RG-AP and others) use /wifidog/<portal_token>/ as their auth server
    wifidog_enabled = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    wifidog_seen_at = db.Column(db.DateTime)            # last ping or request from an access point
    wifidog_down = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())   # "offline" alert sent
    wifidog_gw_id = db.Column(db.String(64))            # last access point id seen
    # RADIUS access points with an external login page (Grandstream, Cambium, CoovaChilli, MikroTik, Meraki): they send
    # guests to /hs/<portal_token>, SafeNet checks the code and hands it back to the device, which asks SafeNet's RADIUS
    hotspot_enabled = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    hotspot_kind = db.Column(db.String(16))             # brand recognised from the last redirect
    hotspot_seen_at = db.Column(db.DateTime)            # last guest sent here by the device
    hotspot_ip = db.Column(db.String(45))               # the site's public IP, learned from guests (RADIUS comes from it)
    hotspot_problem = db.Column(db.String(200))         # why that IP could not be used, shown on Sites
    hotspot_unknown = db.Column(db.String(500))         # last redirect SafeNet did not recognise (for support)
    # UniFi: the controller's guest portal sends guests to /guest/s/<unifi_site>/ on SafeNet, which lets them
    # online through the controller (authorize-guest). SafeNet's hosted controller, or the business's own.
    unifi_hosted = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    unifi_url = db.Column(db.String(255))               # the business's own controller, e.g. https://203.0.113.5:8443
    unifi_user = db.Column(db.String(64))
    unifi_password_enc = db.Column(db.Text)             # secretbox
    unifi_verify_tls = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    unifi_site = db.Column(db.String(64), index=True)   # the controller's short site name ("default", "x7k2m9qa")
    unifi_ssid = db.Column(db.String(32))               # guest Wi-Fi SafeNet made on the hosted controller
    unifi_aps = db.Column(db.String(1000))              # access point MACs seen at this site (tells sites apart)
    unifi_checked_at = db.Column(db.DateTime)
    unifi_synced_at = db.Column(db.DateTime)
    unifi_error = db.Column(db.String(255))
    omada_checked_at = db.Column(db.DateTime)          # last successful connection
    omada_synced_at = db.Column(db.DateTime)           # guests' data usage last read from SafeNet's controller
    omada_scanned_at = db.Column(db.DateTime)          # access points last asked to look for guests' own hotspots
    # The guest Wi-Fi people join here (printed as a 'scan to join' QR code); Omada sites default to the SSID SafeNet made
    wifi_ssid = db.Column(db.String(32))
    wifi_password = db.Column(db.String(63))            # empty: an open network (usual for hotspots)
    omada_error = db.Column(db.String(255))
    # Ruijie Cloud (Reyee RG-RAP access points showing Ruijie's own voucher page): SafeNet creates each code it sells
    # here as a Ruijie voucher too, in the package with the same duration (see ruijie.py)
    ruijie_cloud_url = db.Column(db.String(64))
    ruijie_appid = db.Column(db.String(128))
    ruijie_secret_enc = db.Column(db.Text)              # secretbox
    ruijie_group_id = db.Column(db.String(32))           # the Ruijie Cloud project with this site's access points
    ruijie_group_name = db.Column(db.String(128))
    ruijie_packages = db.Column(db.Text)                 # JSON: the project's voucher packages, read when saved
    ruijie_error = db.Column(db.String(255))
    ruijie_managed = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())  # in SafeNet's Ruijie Cloud account
    ruijie_sn = db.Column(db.String(255))                 # managed: serial numbers of the access points the business gave
    ruijie_ssid = db.Column(db.String(32))                # managed: the Wi-Fi name it asked for
    guest_trial_off = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())   # no "Try free" button here
    ruijie_synced_at = db.Column(db.DateTime)            # guests online last read from Ruijie Cloud (one worker a minute)
    ruijie_clients = db.Column(db.Text(length=16777215))   # JSON: phones on the Wi-Fi then, as Ruijie Cloud lists them
    ruijie_clients_at = db.Column(db.DateTime)
    ruijie_aps = db.Column(db.Text)                       # JSON: the project's access points when last read (online or not)
    ruijie_aps_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def ruijie_ready(self):
        return bool(self.ruijie_cloud_url and self.ruijie_appid and self.ruijie_secret_enc and self.ruijie_group_id)

    @property
    def join_ssid(self):
        return self.wifi_ssid or self.omada_ssid or ''

    @property
    def unifi_ready(self):
        return bool(self.portal_token and self.unifi_site and (self.unifi_hosted or (self.unifi_url and self.unifi_user and self.unifi_password_enc)))

    @property
    def omada_ready(self):
        return bool(self.portal_token and (self.omada_hosted or (self.omada_url and self.omada_user and self.omada_password_enc)))

    def __repr__(self):
        return f'<Site {self.name}>'


class Gateway(db.Model):
    """A SafeNet gateway box; authenticates to the API with its own key."""
    __tablename__ = 'gateways'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    name = db.Column(db.String(64), nullable=False)
    key_prefix = db.Column(db.String(8), nullable=False)       # shown in the UI to tell keys apart
    key_hash = db.Column(db.String(64), unique=True, nullable=False)  # sha256 of the full key
    is_active = db.Column(db.Boolean, default=True)
    last_seen_at = db.Column(db.DateTime)
    last_ip = db.Column(db.String(45))
    is_down = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())   # "offline" alert sent
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    tenant = db.relationship('Tenant')

    def __repr__(self):
        return f'<Gateway {self.name}>'


ROLES = ('viewer', 'staff', 'admin', 'owner')   # increasing permissions; viewer = partner/shareholder, read only


class Admin(UserMixin, db.Model):
    """Admin users for the management interface"""
    __tablename__ = 'admins'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'))   # viewer limited to one site
    language = db.Column(db.String(2), nullable=False, default='en', server_default='en')   # dashboard: en, sw
    role = db.Column(db.String(16), nullable=False, default='owner')     # one of ROLES, or 'agent' (no business: agents.py)
    agent_id = db.Column(db.Integer, db.ForeignKey('agents.id', ondelete='SET NULL'), index=True)
    is_superadmin = db.Column(db.Boolean, nullable=False, default=False)  # platform operator
    email_verified_at = db.Column(db.DateTime)
    push_off = db.Column(db.String(255), nullable=False, default='', server_default='')   # alert kinds turned off: "sale,daily"

    tenant = db.relationship('Tenant')
    agent = db.relationship('Agent', backref='logins')

    def has_role(self, role):
        if self.is_agent:
            return False                 # an agent has no business, so no role in one
        return self.is_superadmin or ROLES.index(self.role or 'staff') >= ROLES.index(role)

    @property
    def is_agent(self):
        """Sells SafeNet to businesses with its own prices; sees only the agent pages (agents.py)."""
        return not self.is_superadmin and self.role == 'agent'

    @property
    def is_viewer(self):
        """Partner / shareholder: may look at everything in their scope, change nothing."""
        return not self.is_superadmin and self.role == 'viewer'
    
    def set_password(self, password):
        """Hash and set password"""
        self.password_hash = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
    
    def check_password(self, password):
        """Verify password"""
        return bcrypt.checkpw(password.encode('utf-8'), self.password_hash.encode('utf-8'))
    
    def __repr__(self):
        return f'<Admin {self.username}>'


class Plan(db.Model):
    """Service plans/groups"""
    __tablename__ = 'plans'
    __table_args__ = (db.UniqueConstraint('tenant_id', 'name', name='uq_plans_tenant_name'),)
    
    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    name = db.Column(db.String(64), nullable=False, index=True)
    # FreeRADIUS group name (radusergroup/radgroupreply). Fixed at creation so
    # renaming a plan never orphans its RADIUS rows; unique across tenants
    # (index uq_plans_group_name, created by migrations.py).
    group_name = db.Column(db.String(64))
    description = db.Column(db.Text)
    vendor = db.Column(db.String(32), default='standard')  # Default vendor for this plan
    is_active = db.Column(db.Boolean, default=True)
    # Bandwidth limits (default for plan)
    upload_speed = db.Column(db.String(32))  # e.g., "10M", "1G"
    download_speed = db.Column(db.String(32))  # e.g., "10M", "1G"
    data_cap = db.Column(db.BigInteger)  # Data cap in bytes (0 = unlimited)
    data_cap_period = db.Column(db.String(10), default='monthly')  # daily, weekly, monthly
    last_reset = db.Column(db.DateTime)  # Last time data cap was reset
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    attributes = db.relationship('PlanAttribute', backref='plan', lazy='dynamic', cascade='all, delete-orphan')
    
    def __repr__(self):
        return f'<Plan {self.name}>'


class PlanAttribute(db.Model):
    """Dynamic RADIUS attributes for plans (vendor-agnostic)"""
    __tablename__ = 'plan_attributes'
    
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('plans.id'), nullable=False)
    attribute = db.Column(db.String(64), nullable=False)
    op = db.Column(db.String(2), nullable=False, default=':=')  # :=, ==, +=, etc.
    value = db.Column(db.String(253), nullable=False)
    vendor = db.Column(db.String(32))  # NULL for standard, or vendor name
    priority = db.Column(db.Integer, default=0)  # For ordering
    
    def __repr__(self):
        vendor_str = f' ({self.vendor})' if self.vendor else ''
        return f'<PlanAttribute {self.attribute}{vendor_str}>'


# FreeRADIUS Standard Tables

class RadCheck(db.Model):
    """User authentication data (FreeRADIUS radcheck)"""
    __tablename__ = 'radcheck'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    attribute = db.Column(db.String(64), nullable=False)
    op = db.Column(db.String(2), nullable=False, default=':=')
    value = db.Column(db.String(253), nullable=False)
    
    def __repr__(self):
        return f'<RadCheck {self.username}>'


class RadReply(db.Model):
    """User reply attributes (FreeRADIUS radreply)"""
    __tablename__ = 'radreply'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    attribute = db.Column(db.String(64), nullable=False)
    op = db.Column(db.String(2), nullable=False, default=':=')
    value = db.Column(db.String(253), nullable=False)
    
    def __repr__(self):
        return f'<RadReply {self.username}>'


class RadUserGroup(db.Model):
    """User to group mapping (FreeRADIUS radusergroup)"""
    __tablename__ = 'radusergroup'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    groupname = db.Column(db.String(64), nullable=False, index=True)
    priority = db.Column(db.Integer, nullable=False, default=1)
    
    def __repr__(self):
        return f'<RadUserGroup {self.username} -> {self.groupname}>'


class RadGroupCheck(db.Model):
    """Group check attributes (FreeRADIUS radgroupcheck)"""
    __tablename__ = 'radgroupcheck'
    
    id = db.Column(db.Integer, primary_key=True)
    groupname = db.Column(db.String(64), nullable=False, index=True)
    attribute = db.Column(db.String(64), nullable=False)
    op = db.Column(db.String(2), nullable=False, default=':=')
    value = db.Column(db.String(253), nullable=False)
    
    def __repr__(self):
        return f'<RadGroupCheck {self.groupname}>'


class RadGroupReply(db.Model):
    """Group reply attributes (FreeRADIUS radgroupreply)"""
    __tablename__ = 'radgroupreply'
    
    id = db.Column(db.Integer, primary_key=True)
    groupname = db.Column(db.String(64), nullable=False, index=True)
    attribute = db.Column(db.String(64), nullable=False)
    op = db.Column(db.String(2), nullable=False, default=':=')
    value = db.Column(db.String(253), nullable=False)
    priority = db.Column(db.Integer, default=0)
    
    def __repr__(self):
        return f'<RadGroupReply {self.groupname}>'


class RadAcct(db.Model):
    """Accounting data (FreeRADIUS radacct)"""
    __tablename__ = 'radacct'
    
    # BIGINT AUTO_INCREMENT in MariaDB; SQLite (tests) only auto-numbers INTEGER keys
    radacctid = db.Column(db.BigInteger().with_variant(db.Integer, 'sqlite'), primary_key=True, autoincrement=True)
    acctsessionid = db.Column(db.String(64), nullable=False, index=True)
    acctuniqueid = db.Column(db.String(32), nullable=False, unique=True, index=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    # NOT NULL DEFAULT '' in database/schema.sql: never insert NULL here
    groupname = db.Column(db.String(64), nullable=False, default='')
    realm = db.Column(db.String(64), default='')
    nasipaddress = db.Column(db.String(15), nullable=False, index=True)
    nasportid = db.Column(db.String(32))
    nasporttype = db.Column(db.String(32))
    acctstarttime = db.Column(db.DateTime, index=True)
    acctupdatetime = db.Column(db.DateTime)
    acctstoptime = db.Column(db.DateTime, index=True)
    acctinterval = db.Column(db.Integer)
    acctsessiontime = db.Column(db.Integer)
    acctauthentic = db.Column(db.String(32))
    connectinfo_start = db.Column(db.String(50))
    connectinfo_stop = db.Column(db.String(50))
    acctinputoctets = db.Column(db.BigInteger)
    acctoutputoctets = db.Column(db.BigInteger)
    calledstationid = db.Column(db.String(50), nullable=False, default='')
    callingstationid = db.Column(db.String(50), nullable=False, default='')
    acctterminatecause = db.Column(db.String(32), nullable=False, default='')
    servicetype = db.Column(db.String(32))
    framedprotocol = db.Column(db.String(32))
    framedipaddress = db.Column(db.String(15), nullable=False, default='', index=True)
    
    def __repr__(self):
        return f'<RadAcct {self.username} @ {self.nasipaddress}>'


class Nas(db.Model):
    """Network Access Servers (FreeRADIUS nas)"""
    __tablename__ = 'nas'
    
    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    nasname = db.Column(db.String(128), nullable=False, unique=True, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    shortname = db.Column(db.String(32), nullable=False)
    type = db.Column(db.String(30), nullable=False, default='other')
    ports = db.Column(db.Integer)
    secret = db.Column(db.String(60), nullable=False)
    server = db.Column(db.String(64))
    community = db.Column(db.String(50))
    description = db.Column(db.String(200))
    vendor = db.Column(db.String(32), default='standard')  # Vendor type
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    def __repr__(self):
        return f'<Nas {self.shortname} ({self.vendor})>'


class RadUser(db.Model):
    """Extended user information (application-specific)"""
    __tablename__ = 'radusers'
    
    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('plans.id'))
    is_active = db.Column(db.Boolean, default=True)
    expires_at = db.Column(db.DateTime)
    notes = db.Column(db.Text)
    # Bandwidth limits (override plan limits if set)
    upload_speed = db.Column(db.String(32))  # e.g., "10M", "1G"
    download_speed = db.Column(db.String(32))  # e.g., "10M", "1G"
    data_cap = db.Column(db.BigInteger)  # Data cap in bytes (0 = unlimited)
    data_cap_period = db.Column(db.String(10), default='monthly')  # daily, weekly, monthly
    last_reset = db.Column(db.DateTime)  # Last time data cap was reset
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationship
    plan = db.relationship('Plan', backref='plan_users')
    
    def __repr__(self):
        return f'<RadUser {self.username}>'


class RadPostAuth(db.Model):
    """Post-authentication logging (FreeRADIUS radpostauth)"""
    __tablename__ = 'radpostauth'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    pass_field = db.Column('pass', db.String(64), nullable=False)  # 'pass' is a MySQL keyword
    reply = db.Column(db.String(32), nullable=False)
    authdate = db.Column(db.DateTime, nullable=False, index=True, default=datetime.utcnow)
    
    def __repr__(self):
        return f'<RadPostAuth {self.username} - {self.reply}>'




# Sites a voucher works at; none means every site of its business
voucher_sites = db.Table(
    'voucher_sites',
    db.Column('voucher_id', db.Integer, db.ForeignKey('vouchers.id', ondelete='CASCADE'), primary_key=True),
    db.Column('site_id', db.Integer, db.ForeignKey('sites.id', ondelete='CASCADE'), primary_key=True, index=True))


class Voucher(db.Model):
    """Prepaid access code: username and password are both `code`.

    Validity starts on the first successful login (set by FreeRADIUS
    post-auth); FreeRADIUS rejects the code once expires_at has passed.
    All timestamps are UTC.
    """
    __tablename__ = 'vouchers'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('plans.id', ondelete='SET NULL'))
    batch = db.Column(db.String(64), index=True)
    validity_minutes = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Numeric(10, 2))
    max_devices = db.Column(db.Integer, nullable=False, default=1, server_default='1')   # devices online at once
    is_free = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())  # marketing free trial
    first_mac = db.Column(db.String(17))    # device that first used it (one free trial per phone)
    ruijie_at = db.Column(db.DateTime)        # when it was last claimed for sending to Ruijie Cloud (a stuck 'sending' is retried)
    ruijie_note = db.Column(db.String(120))   # why it isn't on Ruijie Cloud ('no-package:<minutes>', 'ruijie-codes', or Ruijie's error)
    ruijie_state = db.Column(db.String(8))   # Ruijie Cloud copy: pending, catchup (made before the site joined Ruijie: code kept), sending, ok, failed (None: not needed)
    disabled_reason = db.Column(db.String(120))   # why SafeNet disabled it by itself (e.g. shared through a hotspot)
    status = db.Column(db.String(16), nullable=False, default='unused')  # unused, active, disabled
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    first_used_at = db.Column(db.DateTime)
    expires_at = db.Column(db.DateTime)

    plan = db.relationship('Plan', backref='vouchers')
    sites = db.relationship('Site', secondary=voucher_sites, lazy='selectin')

    def works_at(self, site):
        """True if the code may be used at this site (no sites chosen: all of them)."""
        return site is None or not self.sites or any(s.id == site.id for s in self.sites)

    @property
    def code_final(self):
        """False while it is being made on Ruijie Cloud, which may give it a code of its own: don't show or print it yet."""
        return self.ruijie_state not in ('pending', 'sending')

    @property
    def ruijie_why(self):
        """Why it isn't on Ruijie Cloud, in words."""
        from i18n import tr
        note = self.ruijie_note or ''
        if note.startswith('no-package:'):
            return tr('No Ruijie package lasts {d}: create one in Ruijie Cloud, then press Read packages on Sites. It is sent again by itself.',
                      d=format_minutes(self.validity_minutes))
        if note == 'ruijie-codes':
            return tr('Ruijie Cloud only takes codes it makes itself, and this code was given out already: make a new one.')
        return note or None

    @property
    def state(self):
        """Status for display: unused, active, expired or disabled."""
        if self.status == 'disabled':
            return 'disabled'
        if self.expires_at and self.expires_at <= datetime.utcnow():
            return 'expired'
        return self.status

    @property
    def validity_label(self):
        return format_minutes(self.validity_minutes)

    @property
    def remaining_label(self):
        if not self.expires_at:
            return None
        seconds = (self.expires_at - datetime.utcnow()).total_seconds()
        return format_minutes(int(seconds // 60)) if seconds > 0 else None

    def __repr__(self):
        return f'<Voucher {self.code} ({self.state})>'



class Package(db.Model):
    """Internet package guests can buy on the captive portal.

    Speeds and other RADIUS attributes come from the linked plan; a paid
    purchase becomes a voucher for that plan, valid validity_minutes from
    first login.
    """
    __tablename__ = 'packages'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    name = db.Column(db.String(64), nullable=False)
    description = db.Column(db.String(200))
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)  # NULL = every site
    plan_id = db.Column(db.Integer, db.ForeignKey('plans.id', ondelete='SET NULL'))
    price = db.Column(db.Numeric(10, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default='TZS')
    validity_minutes = db.Column(db.Integer, nullable=False)
    max_devices = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    is_active = db.Column(db.Boolean, default=True)
    show_on_portal = db.Column(db.Boolean, default=True)
    sort_order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    plan = db.relationship('Plan', backref='packages')

    @property
    def validity_label(self):
        return format_minutes(self.validity_minutes)

    def __repr__(self):
        return f'<Package {self.name}>'


class Offer(db.Model):
    """A business's promotion on its packages: extra free time and/or a discount, for one package or all of them,
    at one site or all, between two dates (both optional). The newest matching offer applies to a purchase."""
    __tablename__ = 'offers'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)          # shown to guests, e.g. "Buy 3 days, get 1 day free"
    package_id = db.Column(db.Integer, db.ForeignKey('packages.id', ondelete='CASCADE'), index=True)   # NULL = every package
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='CASCADE'), index=True)         # NULL = every site
    bonus_minutes = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    discount_percent = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    starts_at = db.Column(db.DateTime)                        # UTC; NULL = now
    ends_at = db.Column(db.DateTime)                          # UTC; NULL = until switched off
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    package = db.relationship('Package')
    site = db.relationship('Site')

    def live(self, now=None):
        now = now or datetime.utcnow()
        return self.is_active and (self.starts_at is None or self.starts_at <= now) and (self.ends_at is None or self.ends_at > now)

    def terms(self, package):
        """(price, minutes) of a package bought with this offer."""
        price = package.price
        if self.discount_percent:
            price = (package.price * (100 - self.discount_percent) / 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
        return price, package.validity_minutes + (self.bonus_minutes or 0)


class Payment(db.Model):
    """Mobile-money purchase of a package (ClickPesa USSD push). UTC times."""
    __tablename__ = 'payments'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id'), index=True)
    reference = db.Column(db.String(20), unique=True, nullable=False, index=True)  # ClickPesa orderReference
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    package_id = db.Column(db.Integer, db.ForeignKey('packages.id', ondelete='SET NULL'))
    package_name = db.Column(db.String(64))
    # Copied from the package at purchase time
    plan_id = db.Column(db.Integer, db.ForeignKey('plans.id', ondelete='SET NULL'))
    validity_minutes = db.Column(db.Integer, nullable=False)
    max_devices = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    phone = db.Column(db.String(16), nullable=False, index=True)     # who pays
    gift_phone = db.Column(db.String(16))                             # bought for a friend: the code is sent here
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default='TZS')
    status = db.Column(db.String(16), nullable=False, default='pending', index=True)  # pending, paid, failed
    provider = db.Column(db.String(16), nullable=False, default='clickpesa')
    provider_id = db.Column(db.String(64))
    provider_status = db.Column(db.String(16))
    channel = db.Column(db.String(32))
    message = db.Column(db.String(255))
    nas_identifier = db.Column(db.String(64))
    client_mac = db.Column(db.String(17))
    client_ip = db.Column(db.String(45))
    voucher_id = db.Column(db.Integer, db.ForeignKey('vouchers.id', ondelete='SET NULL'))
    provider_account = db.Column(db.String(16), nullable=False, default='platform')  # whose ClickPesa: platform/own
    fee_amount = db.Column(db.Numeric(10, 2), default=0)      # kept by the platform
    net_amount = db.Column(db.Numeric(10, 2))                 # owed to the tenant
    customer_fee = db.Column(db.Numeric(10, 2), default=0)    # provider's fee, paid by the guest on top of amount
    offer_id = db.Column(db.Integer, db.ForeignKey('offers.id', ondelete='SET NULL'))
    offer_name = db.Column(db.String(80))                      # the offer it was bought with (time/price already in it)
    payer_name = db.Column(db.String(80))                      # the mobile-money account's name, when the provider says it
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    checked_at = db.Column(db.DateTime)
    paid_at = db.Column(db.DateTime)

    tenant = db.relationship('Tenant')
    package = db.relationship('Package')
    plan = db.relationship('Plan')
    voucher = db.relationship('Voucher')

    @property
    def charged(self):
        """What the guest pays: the package price plus the provider's fee."""
        return self.amount + (self.customer_fee or 0)

    def __repr__(self):
        return f'<Payment {self.reference} {self.status}>'


def format_minutes(minutes):
    """90 -> '1h 30m', 2880 -> '2 days'."""
    if minutes >= 1440 and minutes % 1440 == 0:
        days = minutes // 1440
        return f'{days} day{"s" if days != 1 else ""}'
    hours, mins = divmod(minutes, 60)
    if hours >= 24:
        days, hours = divmod(hours, 24)
        return f'{days}d {hours}h'
    if hours and mins:
        return f'{hours}h {mins}m'
    if hours:
        return f'{hours} hour{"s" if hours != 1 else ""}'
    return f'{mins} min'



class PlatformWithdrawal(db.Model):
    """The platform admin taking SafeNet's own profit (fees, SMS charges, subscriptions) out of its Snippe balance."""
    __tablename__ = 'platform_withdrawals'

    id = db.Column(db.Integer, primary_key=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    method = db.Column(db.String(8), nullable=False, default='mobile')     # mobile, bank
    phone = db.Column(db.String(16))
    bank_name = db.Column(db.String(80))
    bank_account = db.Column(db.String(40))
    account_name = db.Column(db.String(100))
    status = db.Column(db.String(16), nullable=False, default='verifying', index=True)  # verifying, sending, paid, failed, cancelled
    payout_ref = db.Column(db.String(20))
    payout_id = db.Column(db.String(64))
    payout_status = db.Column(db.String(16))
    payout_fee = db.Column(db.Numeric(10, 2))
    payout_error = db.Column(db.String(255))
    otp_hash = db.Column(db.String(64))
    otp_expires_at = db.Column(db.DateTime)
    otp_tries = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    otp_sends = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    created_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    processed_at = db.Column(db.DateTime)

    created_by = db.relationship('Admin')

    @property
    def destination(self):
        return f'{self.bank_name} account {self.bank_account}' if self.method == 'bank' else f'mobile money {self.phone}'


class Withdrawal(db.Model):
    """A tenant's request to be paid out its platform-collected balance."""
    __tablename__ = 'withdrawals'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    method = db.Column(db.String(8), nullable=False, default='mobile', server_default='mobile')   # mobile, lipa, bank
    phone = db.Column(db.String(16), nullable=False)          # mobile money number to pay (lipa/bank: for the SMS)
    account_name = db.Column(db.String(100))
    lipa_namba = db.Column(db.String(20))
    lipa_network = db.Column(db.String(40))                   # e.g. Vodacom M-Pesa, as the tenant chose it
    bank_name = db.Column(db.String(80))
    bank_account = db.Column(db.String(40))
    status = db.Column(db.String(16), nullable=False, default='requested', index=True)  # requested, sending, paid, rejected
    # Sent through ClickPesa's or Snippe's payout API (status 'sending' until the provider settles it)
    payout_ref = db.Column(db.String(20))                     # our reference (and idempotency key)
    payout_provider = db.Column(db.String(16))                # clickpesa, snippe
    payout_id = db.Column(db.String(64))                      # the provider's id (Snippe's reference)
    payout_status = db.Column(db.String(16))
    payout_fee = db.Column(db.Numeric(10, 2))                 # what the provider charged SafeNet
    fee_charged = db.Column(db.Numeric(10, 2))                # the payout fee the business pays: taken from what it receives
    payout_receiver = db.Column(db.String(100))               # name ClickPesa found for the number
    payout_error = db.Column(db.String(255))                  # why the last automatic payout failed
    payout_started_at = db.Column(db.DateTime)                # when the provider was last asked to send it

    @property
    def payout_unclear(self):
        """The provider was asked to send it but its answer never came: the money may have left."""
        return self.status == 'sending' and (not self.payout_status or (self.payout_provider == 'snippe' and not self.payout_id))
    reference = db.Column(db.String(64))                      # payout transaction id
    note = db.Column(db.String(255))
    requested_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    processed_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    processed_at = db.Column(db.DateTime)
    # 'verifying': waiting for the code sent by SMS to the business phone (not counted against the balance yet)
    otp_hash = db.Column(db.String(64))
    otp_expires_at = db.Column(db.DateTime)
    otp_tries = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    otp_sends = db.Column(db.Integer, nullable=False, default=0, server_default='0')

    tenant = db.relationship('Tenant')
    requested_by = db.relationship('Admin', foreign_keys=[requested_by_id])
    processed_by = db.relationship('Admin', foreign_keys=[processed_by_id])

    @property
    def sent_amount(self):
        """What reaches the business: the amount less the payout fee it pays."""
        return self.amount - (self.fee_charged or 0)

    @property
    def destination(self):
        """Where the money goes, in words."""
        if self.method == 'lipa':
            return f'Lipa Namba {self.lipa_namba} ({self.lipa_network})'
        if self.method == 'bank':
            return f'{self.bank_name} account {self.bank_account}'
        return f'mobile money {self.phone}'

    def __repr__(self):
        return f'<Withdrawal {self.id} {self.status}>'


class VpnServer(db.Model):
    """The WireGuard hub's public details, published by the safenet-wireguard service."""
    __tablename__ = 'vpn_server'

    id = db.Column(db.Integer, primary_key=True)
    public_key = db.Column(db.String(64), nullable=False)
    listen_port = db.Column(db.Integer, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


class Router(db.Model):
    """A tenant's router (MikroTik etc.) connected over the WireGuard VPN.

    Its tunnel address is unique, so FreeRADIUS can tell routers apart even when
    they share a public IP; the matching nas row carries the RADIUS secret.
    """
    __tablename__ = 'routers'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    name = db.Column(db.String(64), nullable=False)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    vendor = db.Column(db.String(16), nullable=False, default='mikrotik')
    tunnel_ip = db.Column(db.String(15), unique=True, nullable=False)
    public_key = db.Column(db.String(64), unique=True, nullable=False)
    private_key_enc = db.Column(db.Text, nullable=False)       # secretbox; only used to build the setup script
    nas_id = db.Column(db.Integer, db.ForeignKey('nas.id', ondelete='SET NULL'))
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    last_handshake_at = db.Column(db.DateTime)                  # updated by safenet-wireguard
    rx_bytes = db.Column(db.BigInteger, default=0)
    tx_bytes = db.Column(db.BigInteger, default=0)
    is_down = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())   # "offline" alert sent
    api_password_enc = db.Column(db.Text)                       # SafeNet's own user on a MikroTik (secretbox): stats and control
    stats = db.Column(db.Text)                                  # JSON: what the router last said (routeros.read, without the guests)
    stats_at = db.Column(db.DateTime)
    stats_error = db.Column(db.String(16))                      # why the last read failed (RouterError.kind), None = it worked
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    tenant = db.relationship('Tenant')
    nas = db.relationship('Nas')

    def __repr__(self):
        return f'<Router {self.name} {self.tunnel_ip}>'


class WifidogSession(db.Model):
    """A guest let in through a WiFiDog access point: the token SafeNet hands the
    access point, and the session it then reports on (counters every minute or so)."""
    __tablename__ = 'wifidog_sessions'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False, index=True)
    token = db.Column(db.String(48), unique=True, nullable=False, index=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    mac = db.Column(db.String(17))
    ip = db.Column(db.String(45))
    gw_id = db.Column(db.String(64))
    status = db.Column(db.String(12), nullable=False, default='new')   # new, active, ended
    expires_at = db.Column(db.DateTime, nullable=False)
    acct_uid = db.Column(db.String(32))                                 # radacct.acctuniqueid of the session
    incoming = db.Column(db.BigInteger, default=0)                      # bytes to the guest
    outgoing = db.Column(db.BigInteger, default=0)                      # bytes from the guest
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_seen_at = db.Column(db.DateTime)
    ended_at = db.Column(db.DateTime)


class PlatformSetting(db.Model):
    """Platform-wide settings the platform admin changes in the UI (e.g. the SafeNet Pay provider)."""
    __tablename__ = 'platform_settings'

    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.String(255))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class OmadaCounter(db.Model):
    """Last traffic counters the controller reported for an Omada guest session (radacct row), so usage is added up
    correctly even when the controller's counters restart (the phone reconnected)."""
    __tablename__ = 'omada_counters'

    radacct_id = db.Column(db.BigInteger, primary_key=True, autoincrement=False)
    down = db.Column(db.BigInteger, nullable=False, default=0)
    up = db.Column(db.BigInteger, nullable=False, default=0)


class RateEvent(db.Model):
    """One attempt (e.g. a failed login) counted against a limit; shared by all web workers."""
    __tablename__ = 'rate_events'

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(16), nullable=False)
    key = db.Column(db.String(128), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (db.Index('ix_rate_events_kind_key_created', 'kind', 'key', 'created_at'),)


class SessionKick(db.Model):
    """Admin asked to disconnect a user now; gateways pick it up on their next check."""
    __tablename__ = 'session_kicks'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    username = db.Column(db.String(64), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    consumed_at = db.Column(db.DateTime)



class BillingPlan(db.Model):
    """What tenants pay the platform each month."""
    __tablename__ = 'billing_plans'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), nullable=False)
    description = db.Column(db.String(255))
    price = db.Column(db.Numeric(10, 2), nullable=False)       # per 30 days
    price_yearly = db.Column(db.Numeric(10, 2))                # 12 months at once; NULL = 12 x price
    currency = db.Column(db.String(3), nullable=False, default='TZS')
    max_routers = db.Column(db.Integer)                        # NULL = unlimited
    max_gateways = db.Column(db.Integer)
    max_sites = db.Column(db.Integer)
    max_customers = db.Column(db.Integer)                      # subscriber accounts (vouchers are unlimited)
    max_staff = db.Column(db.Integer)                          # team accounts, owner included

    def amount_for(self, months):
        if months == 12 and self.price_yearly is not None:
            return self.price_yearly
        return self.price * months
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f'<BillingPlan {self.name}>'


class SubscriptionPayment(db.Model):
    """A tenant paying the platform for months of service (ClickPesa USSD push)."""
    __tablename__ = 'subscription_payments'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    billing_plan_id = db.Column(db.Integer, db.ForeignKey('billing_plans.id', ondelete='SET NULL'))
    plan_name = db.Column(db.String(64))
    months = db.Column(db.Integer, nullable=False)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default='TZS')
    phone = db.Column(db.String(16))
    method = db.Column(db.String(16), nullable=False, default='clickpesa')   # clickpesa, manual
    reference = db.Column(db.String(20), unique=True, nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default='pending')     # pending, paid, failed, review
    provider_id = db.Column(db.String(64))
    provider_status = db.Column(db.String(16))
    channel = db.Column(db.String(32))
    message = db.Column(db.String(255))
    period_start = db.Column(db.DateTime)
    period_end = db.Column(db.DateTime)
    created_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    checked_at = db.Column(db.DateTime)
    paid_at = db.Column(db.DateTime)

    sms_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0, server_default='0')   # guest SMS included in amount
    balance_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0, server_default='0')  # paid from its SafeNet Pay balance
    fee_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0, server_default='0')  # mobile-money fee, on top (the business pays it)

    agent_id = db.Column(db.Integer, db.ForeignKey('agents.id', ondelete='SET NULL'), index=True)
    agent_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0, server_default='0')   # the agent's profit, inside amount
    agent = db.relationship('Agent')

    @property
    def pushed(self):
        """What is asked by mobile money: the amount less what the business's balance paid, plus the provider's fee."""
        return self.amount - (self.balance_amount or 0) + (self.fee_amount or 0)

    tenant = db.relationship('Tenant')
    billing_plan = db.relationship('BillingPlan')

    def __repr__(self):
        return f'<SubscriptionPayment {self.reference} {self.status}>'


class Agent(db.Model):
    """Someone who brings businesses to SafeNet through their own link (/a/<code>) and sells the plans at their own
    prices. What a business pays above SafeNet's price is the agent's profit. Their login is an Admin with role 'agent'."""
    __tablename__ = 'agents'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(16), nullable=False)            # 255...: shown to customers, and where the profit is paid
    place = db.Column(db.String(120))                           # town or area
    about = db.Column(db.String(500))                           # from the application
    note = db.Column(db.String(255))                            # the platform team's
    status = db.Column(db.String(12), nullable=False, default='pending', index=True)   # pending, active, suspended, rejected
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    approved_at = db.Column(db.DateTime)

    prices = db.relationship('AgentPrice', backref='agent', cascade='all, delete-orphan')

    @property
    def local_phone(self):
        return '0' + self.phone[3:] if self.phone and self.phone.startswith('255') else self.phone

    def __repr__(self):
        return f'<Agent {self.code} {self.status}>'


class AgentPrice(db.Model):
    """What one agent's customers pay for a SafeNet plan (no row: SafeNet's own price)."""
    __tablename__ = 'agent_prices'
    __table_args__ = (db.UniqueConstraint('agent_id', 'billing_plan_id', name='uq_agent_price'),)

    id = db.Column(db.Integer, primary_key=True)
    agent_id = db.Column(db.Integer, db.ForeignKey('agents.id', ondelete='CASCADE'), nullable=False, index=True)
    billing_plan_id = db.Column(db.Integer, db.ForeignKey('billing_plans.id', ondelete='CASCADE'), nullable=False, index=True)
    price = db.Column(db.Numeric(10, 2), nullable=False)        # per 30 days
    price_yearly = db.Column(db.Numeric(10, 2))                 # NULL: SafeNet's yearly price + 12 x the monthly profit
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AgentWithdrawal(db.Model):
    """An agent taking out profit, to their registered phone. The platform admin sends it (Platform: Agents)."""
    __tablename__ = 'agent_withdrawals'

    id = db.Column(db.Integer, primary_key=True)
    agent_id = db.Column(db.Integer, db.ForeignKey('agents.id', ondelete='CASCADE'), nullable=False, index=True)
    amount = db.Column(db.Numeric(10, 2), nullable=False)       # what comes off the balance: what is sent + fee_charged
    fee_charged = db.Column(db.Numeric(10, 2), nullable=False, default=0, server_default='0')
    phone = db.Column(db.String(16), nullable=False)
    status = db.Column(db.String(16), nullable=False, default='requested', index=True)   # requested, sending, paid, rejected
    payout_ref = db.Column(db.String(20), index=True)           # ours: Snippe's idempotency key
    payout_id = db.Column(db.String(64), index=True)
    payout_status = db.Column(db.String(16))
    payout_fee = db.Column(db.Numeric(10, 2))                   # what Snippe charged SafeNet
    payout_error = db.Column(db.String(255))
    reference = db.Column(db.String(64))                        # of a payment made by hand
    note = db.Column(db.String(255))                            # why it was rejected
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    processed_at = db.Column(db.DateTime)
    processed_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))

    agent = db.relationship('Agent')
    processed_by = db.relationship('Admin')

    @property
    def sent_amount(self):
        return self.amount - (self.fee_charged or 0)


class WalletDeposit(db.Model):
    """Money a business adds to its SafeNet Pay balance by mobile money, for SMS and its SafeNet plan (not withdrawable),
    or an agent adds to their profit balance (agent_id, no business) to reach what a withdrawal needs."""
    __tablename__ = 'wallet_deposits'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=True, index=True)
    agent_id = db.Column(db.Integer, db.ForeignKey('agents.id', ondelete='CASCADE'), nullable=True, index=True)
    amount = db.Column(db.Numeric(10, 2), nullable=False)                     # what the balance gets
    fee_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0, server_default='0')   # mobile-money fee, on top
    currency = db.Column(db.String(3), nullable=False, default='TZS')
    phone = db.Column(db.String(16), nullable=False)
    method = db.Column(db.String(16), nullable=False)                         # clickpesa, snippe
    reference = db.Column(db.String(20), unique=True, nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default='pending', index=True)   # pending, paid, failed, review
    provider_id = db.Column(db.String(64), index=True)
    provider_status = db.Column(db.String(16))
    channel = db.Column(db.String(32))
    message = db.Column(db.String(255))
    created_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    checked_at = db.Column(db.DateTime)
    paid_at = db.Column(db.DateTime)

    @property
    def pushed(self):
        return self.amount + (self.fee_amount or 0)

    tenant = db.relationship('Tenant')


class SiteAddress(db.Model):
    """A public internet address a site was seen from (its login pages, access points, gateway box), so the mobile app
    can tell which SafeNet Wi-Fi a phone is on: the app's request comes from the same address."""
    __tablename__ = 'site_addresses'
    __table_args__ = (db.UniqueConstraint('site_id', 'ip', name='uq_site_address'),)

    id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False, index=True)
    ip = db.Column(db.String(45), nullable=False, index=True)
    seen_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    hits = db.Column(db.Integer, nullable=False, default=1)


class RuijieUsage(db.Model):
    """Requests SafeNet made to Ruijie Cloud with one App ID on one day (UTC); Ruijie allows 5,000 a day."""
    __tablename__ = 'ruijie_usage'
    __table_args__ = (db.UniqueConstraint('appid', 'day', name='uq_ruijie_usage'),)

    id = db.Column(db.Integer, primary_key=True)
    appid = db.Column(db.String(64), nullable=False)
    day = db.Column(db.Date, nullable=False)
    calls = db.Column(db.Integer, nullable=False, default=0)
    sync_calls = db.Column(db.Integer, nullable=False, default=0)


class SmsCampaign(db.Model):
    """An offer sent by SMS to a business's customers (phones that paid before). Each SMS is an SmsCharge (kind 'offer')."""
    __tablename__ = 'sms_campaigns'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'))        # NULL = customers of every site
    offer_id = db.Column(db.Integer, db.ForeignKey('offers.id', ondelete='SET NULL'))
    kind = db.Column(db.String(16), nullable=False, default='offer', server_default='offer')   # offer, notice, outage
    text = db.Column(db.String(640), nullable=False)            # as written by the owner (the stop link is added per customer)
    days = db.Column(db.Integer)                                # customers who paid in the last N days (NULL = ever)
    recipients = db.Column(db.Integer, nullable=False, default=0)
    sent = db.Column(db.Integer, nullable=False, default=0)     # accepted by the SMS gateway so far
    parts = db.Column(db.Integer, nullable=False, default=1)
    amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    status = db.Column(db.String(16), nullable=False, default='sending')    # sending, done
    created_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    site = db.relationship('Site')
    offer = db.relationship('Offer')


class Outage(db.Model):
    """The internet was down at a site: guests who had a package running then got the lost time back
    (their code's end moved later, or a free code where Ruijie Cloud keeps the time)."""
    __tablename__ = 'outages'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'))
    starts_at = db.Column(db.DateTime, nullable=False)          # UTC
    ends_at = db.Column(db.DateTime, nullable=False)
    note = db.Column(db.String(120))
    campaign_id = db.Column(db.Integer, db.ForeignKey('sms_campaigns.id', ondelete='SET NULL'))
    created_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    site = db.relationship('Site')
    credits = db.relationship('OutageCredit', backref='outage', lazy='selectin')


class OutageCredit(db.Model):
    """One code made up for after an outage (each code at most once per outage time)."""
    __tablename__ = 'outage_credits'

    id = db.Column(db.Integer, primary_key=True)
    outage_id = db.Column(db.Integer, db.ForeignKey('outages.id', ondelete='CASCADE'), nullable=False, index=True)
    voucher_id = db.Column(db.Integer, db.ForeignKey('vouchers.id', ondelete='CASCADE'), nullable=False, index=True)
    minutes = db.Column(db.Integer, nullable=False)              # time given back
    gift_voucher_id = db.Column(db.Integer, db.ForeignKey('vouchers.id', ondelete='SET NULL'))    # Reyee: the free code
    phone = db.Column(db.String(16))

    voucher = db.relationship('Voucher', foreign_keys=[voucher_id])
    gift = db.relationship('Voucher', foreign_keys=[gift_voucher_id])


class SmsContact(db.Model):
    """A business's customer (one phone): added when they first pay, with what they bought; the short code in their
    SMS links, and whether they said stop to offers. The owner can give them a name, tags and a note."""
    __tablename__ = 'sms_contacts'
    __table_args__ = (db.UniqueConstraint('tenant_id', 'phone', name='uq_sms_contact'),)

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    phone = db.Column(db.String(16), nullable=False)
    token = db.Column(db.String(12), nullable=False, unique=True)
    stopped_at = db.Column(db.DateTime)                         # no more offers from this business
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    name = db.Column(db.String(80))                             # from the payment when the provider gives it, or typed by the owner
    purchases = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    spent = db.Column(db.Numeric(12, 2), nullable=False, default=0, server_default='0')
    first_paid_at = db.Column(db.DateTime)
    last_paid_at = db.Column(db.DateTime, index=True)
    last_site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'))
    last_package = db.Column(db.String(64))
    tags = db.Column(db.String(160))                            # comma separated, e.g. "students, hostel"
    note = db.Column(db.String(255))

    last_site = db.relationship('Site')

    @property
    def tag_list(self):
        return [t.strip() for t in (self.tags or '').split(',') if t.strip()]

    @property
    def local_phone(self):
        return '0' + self.phone[3:] if self.phone and self.phone.startswith('255') else self.phone

    tenant = db.relationship('Tenant')


class SmsCharge(db.Model):
    """An SMS sent to a tenant's guest (voucher code), charged to the tenant: taken from its SafeNet Pay
    balance ('balance'), or added to its next SafeNet bill ('bill') when guests pay into its own account."""
    __tablename__ = 'sms_charges'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='SET NULL'))
    phone = db.Column(db.String(16), nullable=False)
    kind = db.Column(db.String(16), nullable=False)            # voucher, gift, receipt, offer (guests); sale, daily (to the owner)
    parts = db.Column(db.Integer, nullable=False, default=1)   # a long message is billed as several SMS
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    method = db.Column(db.String(8), nullable=False)           # balance, bill
    subscription_payment_id = db.Column(db.Integer, db.ForeignKey('subscription_payments.id', ondelete='SET NULL'), index=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey('sms_campaigns.id', ondelete='SET NULL'), index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    def __repr__(self):
        return f'<SmsCharge {self.tenant_id} {self.amount}>'


class Expense(db.Model):
    """Money a business spent on a site (equipment, installation, posters, rent...), recorded by hand so the
    owner can set what went in against what the site earned. site_id NULL: shared by the whole business."""
    __tablename__ = 'expenses'

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False, index=True)
    site_id = db.Column(db.Integer, db.ForeignKey('sites.id', ondelete='SET NULL'), index=True)
    spent_on = db.Column(db.Date, nullable=False, index=True)
    category = db.Column(db.String(16), nullable=False, default='other')
    description = db.Column(db.String(200), nullable=False)
    paid_to = db.Column(db.String(100))
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    # one_time (bought once: equipment, installation), recurring (paid again and again: internet, rent, salaries),
    # maintenance (fixing things: internet or access point problems, spare parts, technician charges)
    kind = db.Column(db.String(12), nullable=False, default='one_time')
    repeat_every = db.Column(db.String(8))             # recurring: 'month' or 'year' (SafeNet adds each one when due)
    repeat_ends = db.Column(db.Date)                   # recurring: last payment (None: until changed)
    repeat_next = db.Column(db.Date)                   # recurring: the next payment SafeNet adds (deleted ones stay deleted)
    repeat_of_id = db.Column(db.Integer, db.ForeignKey('expenses.id', ondelete='SET NULL'), index=True)  # added from this one
    created_by_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    site = db.relationship('Site')
    created_by = db.relationship('Admin')
    repeat_of = db.relationship('Expense', remote_side=[id])

    __table_args__ = (db.UniqueConstraint('repeat_of_id', 'spent_on', name='uq_expenses_repeat'),)

    def __repr__(self):
        return f'<Expense {self.tenant_id} {self.amount}>'


class DeletionRequest(db.Model):
    """Someone asked for their SafeNet account and data to be deleted (from the app or /delete-account). The platform
    team checks who it is and deletes it (Platform: Deletions); payment records the law requires are kept."""
    __tablename__ = 'deletion_requests'

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(16), nullable=False)               # business, guest
    account = db.Column(db.String(120), nullable=False)           # username/email, or phone number
    contact = db.Column(db.String(120))                           # how to reach them about it
    reason = db.Column(db.String(500))
    source = db.Column(db.String(8), nullable=False, default='web')   # web, app (signed in: who it is is known)
    verified = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='SET NULL'))     # the signed-in business account
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='SET NULL'))
    status = db.Column(db.String(12), nullable=False, default='new', server_default='new', index=True)  # new, done, rejected
    note = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    done_at = db.Column(db.DateTime)

    tenant = db.relationship('Tenant')


class PushDevice(db.Model):
    """A phone signed in to the SafeNet app that gets push notifications (its Firebase token)."""
    __tablename__ = 'push_devices'

    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='CASCADE'), nullable=False, index=True)
    token = db.Column(db.String(255), nullable=False, unique=True)
    platform = db.Column(db.String(8), nullable=False, default='android')    # android, ios
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_seen_at = db.Column(db.DateTime, default=datetime.utcnow)

    admin = db.relationship('Admin')


class Notification(db.Model):
    """An alert for one person (sale, device offline, withdrawal...): pushed to their phones and kept in the app's list."""
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id', ondelete='CASCADE'), nullable=False, index=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey('tenants.id', ondelete='CASCADE'), index=True)
    kind = db.Column(db.String(16), nullable=False)               # sale, daily, device, withdrawal, billing, news, platform
    title = db.Column(db.String(140), nullable=False)
    body = db.Column(db.String(500), nullable=False, default='')
    link = db.Column(db.String(32))                                # app screen to open: payments, earnings, sites, billing...
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    read_at = db.Column(db.DateTime)
