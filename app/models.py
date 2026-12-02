# app/models.py
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from app.extensions import db
from sqlalchemy.orm import validates
from datetime import datetime
from zoneinfo import ZoneInfo
# Timestamps are stored as naive Manila time; see app/utils/timeutil.py
# for why an aware datetime must never be saved into these columns.
from app.utils.timeutil import manila_now

class Location(db.Model):
    __tablename__ = 'location'
    
    location_id = db.Column(db.Integer, primary_key=True)
    psgc_code = db.Column(db.String(20), unique=True, nullable=True)  # Standard Philippine PSGC Code
    region = db.Column(db.String(100), nullable=False)
    province = db.Column(db.String(100), nullable=False)
    municipality = db.Column(db.String(100), nullable=False)
    barangay = db.Column(db.String(100), nullable=False)
        # --- Site characteristics (Objective 1) ---
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    elevation_m = db.Column(db.Float, nullable=True)
    avg_temp_c = db.Column(db.Float, nullable=True)
    annual_rainfall_mm = db.Column(db.Float, nullable=True)
    soil_type = db.Column(db.String(100), nullable=True)
    soil_texture = db.Column(db.String(50), nullable=True)
    agro_ecological_zone = db.Column(db.String(50), nullable=True)
    coastal_exposure = db.Column(db.Integer, nullable=True)

    # Relationship to Site
    sites = db.relationship('Site', backref='location', lazy=True)


class Organization(db.Model):
    __tablename__ = 'organization'
    
    organization_id = db.Column(db.Integer, primary_key=True)
    organization_name = db.Column(db.String(150), nullable=False)
    organization_type = db.Column(db.String(100), nullable=False)
    # Simulated rows stand in for districts without real records, to show
    # a province-wide rollout. Never used in a stated finding.
    is_simulated = db.Column(db.Boolean, nullable=False, default=False,
                             server_default=db.false())

    # The invite link is /join/<join_token>. A leader regenerates it, and
    # the old one then stops working. NULL until first needed.
    join_token = db.Column(db.String(64), unique=True, nullable=True)

    # The CENRO that covers the organization, taken from its sites when
    # they all sit in one CENRO. NULL means the provincial office handles
    # its requests and members.
    cenro = db.Column(db.String(100), nullable=True)

    # Relationships
    users = db.relationship('User', backref='organization', lazy=True)
    sites = db.relationship('Site', backref='organization', lazy=True)


class User(db.Model):
    __tablename__ = 'users'
    
    user_id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(db.Integer, db.ForeignKey('organization.organization_id'), nullable=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email_address = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='normal_user')  # 'normal_user', 'field_officer', 'admin'
    cenro = db.Column(db.String(100), nullable=True)

    # Optional profile details. They prefill the request form's contact
    # fields. contact_number is a PH mobile number, 09XXXXXXXXX.
    full_name = db.Column(db.String(120), nullable=True)
    contact_number = db.Column(db.String(11), nullable=True)

    # The barangay picked at sign-up. It is the default for the species
    # recommendation page, and the holder can still pick another there.
    # Nullable: accounts made before this column have none.
    location_id = db.Column(
        db.Integer, db.ForeignKey('location.location_id'), nullable=True
    )

    # Accounts are deactivated, never deleted.
    #
    # Eight foreign keys point at users.user_id - the audit log, who
    # approved a report, who published a boundary, who submitted a
    # request. Deleting a row out from under those either destroys the
    # audit trail or orphans an official record. Deactivating keeps every
    # reference intact and simply stops the account logging in.
    is_active = db.Column(
        db.Boolean, nullable=False,
        default=True, server_default=db.true(),
    )

    # Set when an administrator creates the account or resets the
    # password. Cleared once the holder chooses their own.
    #
    # server_default is required: the table already has rows, and a NOT
    # NULL column added without one fails on an existing database.
    must_change_password = db.Column(
        db.Boolean, nullable=False, default=False,
        server_default=db.false()
    )
    password_changed_at = db.Column(db.DateTime, nullable=True)

    # Wrong passwords in a row. At LOGIN_MAX_ATTEMPTS the login is locked
    # until locked_until (Manila time) and the count starts again.
    failed_login_count = db.Column(
        db.Integer, nullable=False, default=0, server_default='0'
    )
    locked_until = db.Column(db.DateTime, nullable=True)

    # When the holder finished or skipped the first-time tour (Manila
    # time). None means the Dashboard starts it on their next visit.
    # Stored here, not in the browser, so it shows once per person
    # rather than once per device.
    tour_completed_at = db.Column(db.DateTime, nullable=True)
    # The tour version the user last finished (app/utils/tour.py). NULL
    # means version 1, the tour before versions existed.
    tour_version = db.Column(db.Integer, nullable=True)

    # False only from signing up until the emailed link is opened; the
    # login refuses until then. True for every other account: an
    # administrator vouches for the ones they create, and accounts older
    # than this check were never asked. Opening a password reset link
    # proves the address too, so it also sets this.
    email_verified = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )

    # Membership of the organization in organization_id.
    #   org_role:   'leader' or 'member'. NULL with no organization.
    #   org_status: 'pending' until a leader approves, then 'active'.
    # Leader is separate from the system role: a leader stays normal_user.
    org_role = db.Column(db.String(10), nullable=True)
    org_status = db.Column(db.String(10), nullable=True)

    # Relationships
    # reports = db.relationship('MonitoringReport', backref='officer', lazy=True)
    notifications = db.relationship('Notification', backref='user', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Site(db.Model):
    __tablename__ = 'site'
    
    site_id = db.Column(db.Integer, primary_key=True)
    location_id = db.Column(db.Integer, db.ForeignKey('location.location_id'), nullable=False)
    organization_id = db.Column(db.Integer, db.ForeignKey('organization.organization_id'), nullable=False)
    site_name = db.Column(db.String(150), nullable=False)
    area_size_ha = db.Column(db.Float, nullable=False)
    boundary_geojson = db.Column(db.Text, nullable=True)
    boundary_published = db.Column(db.Boolean, default=False,
                                   server_default=db.false(),
                                   nullable=False)
    boundary_published_by = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True
    )
    boundary_published_at = db.Column(db.DateTime, nullable=True)
    boundary_source_report_id = db.Column(db.Integer, nullable=True)
    # set instead when the published boundary came from a site visit
    boundary_source_visit_id = db.Column(db.Integer, nullable=True)
    boundary_area_ha = db.Column(db.Float, nullable=True)
    boundary_captured_at = db.Column(db.DateTime, nullable=True)
    date_established = db.Column(db.Date, nullable=False, default=datetime.utcnow)
    site_status = db.Column(db.String(50), nullable=False, default='Active')
    # Simulated: see Organization.is_simulated.
    is_simulated = db.Column(db.Boolean, nullable=False, default=False,
                             server_default=db.false())
    climate_zone = db.Column(db.String(100), nullable=True)
    soil_type = db.Column(db.String(100), nullable=True)
    site_code = db.Column(db.String(50), unique=True, nullable=True)
    zone_type = db.Column(db.String(50), nullable=True)
    loa_contract_code = db.Column(db.String(50), nullable=True)
    year_contracted = db.Column(db.Integer, nullable=True)
    area_contracted_ha = db.Column(db.Float, nullable=True)
    date_contract_executed = db.Column(db.Date, nullable=True)
    date_contract_expiry = db.Column(db.Date, nullable=True)
    project_cost_3yr = db.Column(db.Numeric(12, 2), nullable=True)
    retention_fee_amount_paid = db.Column(db.Numeric(12, 2), nullable=True)
    retention_fee_date_paid = db.Column(db.Date, nullable=True)
    amount_under_land_improvement = db.Column(db.Numeric(12, 2), nullable=True)
    amount_still_in_cip = db.Column(db.Numeric(12, 2), nullable=True)
    penro = db.Column(db.String(100), nullable=True)
    cenro = db.Column(db.String(100), nullable=True)
    congressional_district = db.Column(db.String(20), nullable=True)
    land_classification = db.Column(db.String(50), nullable=True)
    major_land_use = db.Column(db.String(200), nullable=True)
    contact_person = db.Column(db.String(120), nullable=True)
    component = db.Column(db.String(100), nullable=True)
    commodity = db.Column(db.String(200), nullable=True)

    # Relationship
    reforestation_records = db.relationship('ReforestationRecord', backref='site', lazy=True)

    # The request this site was created from, when it came through the
    # request process rather than the DENR import. Unique, so one request
    # can never produce two sites.
    #
    # The requester's drawn area is NOT copied into boundary_geojson. It
    # stays on the request and is shown as a temporary proposed area until
    # the province publishes a GPS boundary; see proposed_area_for_site().
    source_request_id = db.Column(
        db.Integer, db.ForeignKey('request.request_id'),
        nullable=True, unique=True,
    )
    source_request = db.relationship(
        'Request', foreign_keys=[source_request_id],
        backref=db.backref('created_site', uselist=False),
    )


class TreeSpecie(db.Model):
    __tablename__ = 'tree_specie'
    
    tree_id = db.Column(db.Integer, primary_key=True)
    specie_name = db.Column(db.String(100), nullable=False)
    scientific_name = db.Column(db.String(150), nullable=True)
    native_to = db.Column(db.String(100), nullable=True)
        # --- Ecological tolerance ranges (Objective 2) ---
    min_rainfall_mm = db.Column(db.Float, nullable=True)
    max_rainfall_mm = db.Column(db.Float, nullable=True)
    min_elevation_m = db.Column(db.Float, nullable=True)
    max_elevation_m = db.Column(db.Float, nullable=True)
    min_temp_c = db.Column(db.Float, nullable=True)
    max_temp_c = db.Column(db.Float, nullable=True)
    preferred_soil = db.Column(db.String(200), nullable=True)
    source = db.Column(db.String(300), nullable=True)
    is_reference = db.Column(db.Boolean, default=False, server_default=db.false(), nullable=False)
    salinity_requirement = db.Column(db.Integer, nullable=True)
    # Path under static/, e.g. "uploads/species/sp12_20260913101500.jpg".
    # NULL means no photo; the page shows a default image instead.
    photo_url = db.Column(db.String(300), nullable=True)

    # Saved Wikipedia summary for the species info panel. Fetched once,
    # then served from here. wiki_fetched_at set with wiki_extract NULL
    # means "Wikipedia was checked and had no article".
    wiki_title = db.Column(db.String(300), nullable=True)
    wiki_extract = db.Column(db.Text, nullable=True)
    wiki_url = db.Column(db.String(500), nullable=True)
    wiki_fetched_at = db.Column(db.DateTime, nullable=True)

    # Relationship
    reforestation_records = db.relationship('ReforestationRecord', backref='species', lazy=True)


class SpeciesCategory(db.Model):
    """
    One CENRO use category for one species (Timber, Agroforestry, ...).

    A row per pair, so a species can be in several. The allowed names
    are SPECIES_CATEGORIES in app/services/recommender.py; rows are
    loaded by scripts/tools/load_species_categories.py.
    """
    __tablename__ = 'species_category'

    id = db.Column(db.Integer, primary_key=True)
    species_id = db.Column(
        db.Integer,
        db.ForeignKey('tree_specie.tree_id', ondelete='CASCADE'),
        nullable=False, index=True,
    )
    category = db.Column(db.String(50), nullable=False)

    __table_args__ = (
        db.UniqueConstraint('species_id', 'category',
                            name='uq_species_category'),
    )


class ReforestationRecord(db.Model):
    __tablename__ = 'reforestation_record'
    
    record_id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey('site.site_id'), nullable=False)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree_specie.tree_id'), nullable=False)
    # None when the source gave no date; date_planted_unknown is then True.
    # Never filled with the day of the import.
    date_planted = db.Column(db.Date, nullable=True)
    date_planted_unknown = db.Column(
        db.Boolean, nullable=False, default=False, server_default=db.false())
    target_quantity = db.Column(db.Integer, nullable=False)
    actual_quantity_planted = db.Column(db.Integer, nullable=True)
    survival_rate = db.Column(db.Float, nullable=True)
    date_validated = db.Column(db.Date, nullable=True)

    # Relationship
    reports = db.relationship('MonitoringReport', backref='reforestation_record', lazy=True)


class MonitoringReport(db.Model):
    __tablename__ = 'monitoring_report'

    report_id = db.Column(db.Integer, primary_key=True)
    record_id = db.Column(
        db.Integer,
        db.ForeignKey('reforestation_record.record_id'),
        nullable=False
    )
    site_id = db.Column(
        db.Integer, db.ForeignKey('site.site_id'), nullable=True
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=False
    )

    monitoring_date = db.Column(db.Date, nullable=False,
                                default=datetime.utcnow)

    # --- computed from the sampling plots, never typed by the officer ---
    # None means unknown: the site has no "seedlings actually planted" on
    # record (sites made from a request start without one), so survivors
    # cannot be turned into a rate. Never stored as 0, which would read as
    # every seedling dead and pull down every average it joins.
    survival_rate = db.Column(db.Float, nullable=True)
    plots_recorded = db.Column(db.Integer, nullable=True)
    plot_size_sqm = db.Column(db.Float, nullable=True)
    total_counted = db.Column(db.Integer, nullable=True)
    mean_per_plot = db.Column(db.Float, nullable=True)
    stdev_per_plot = db.Column(db.Float, nullable=True)
    density_per_ha = db.Column(db.Float, nullable=True)
    estimated_survivors = db.Column(db.Integer, nullable=True)
    sampling_intensity = db.Column(db.Float, nullable=True)

    # --- boundary reconstructed from GPS corner photos ---
    captured_area_ha = db.Column(db.Float, nullable=True)
    area_difference_pct = db.Column(db.Float, nullable=True)
    boundary_geojson = db.Column(db.Text, nullable=True)

    remarks = db.Column(db.Text, nullable=True)

    record_version = db.Column(db.Integer, nullable=False, default=1)
    approval_status = db.Column(db.String(30), nullable=False,
                                default='Pending')
    review_note = db.Column(db.Text, nullable=True)
    reviewed_by = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True
    )
    date_reviewed = db.Column(db.DateTime, nullable=True)
    # Not Applicable | Pending Publication | Published | Declined
    #
    # Separate from approval_status on purpose. A CENRO admin decides
    # whether the field work is sound; the provincial administrator
    # decides whether it becomes the official boundary of record.
    publication_status = db.Column(db.String(30), nullable=False,
                                   default='Not Applicable',
                                   server_default='Not Applicable')
    published_by = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True
    )
    published_at = db.Column(db.DateTime, nullable=True)
    publication_note = db.Column(db.Text, nullable=True)

    submitted_at = db.Column(
        db.DateTime,
        nullable=False,
        default=manila_now
    )

    # relationships
    photos = db.relationship('MonitoringPhoto', backref='report',
                             lazy=True, cascade="all, delete-orphan")
    plots = db.relationship('MonitoringPlot', backref='report',
                            lazy=True, cascade="all, delete-orphan")
    notifications = db.relationship('Notification', backref='report',
                                    lazy=True)

    site = db.relationship('Site', backref='monitoring_reports')
    officer = db.relationship(
        'User',
        foreign_keys=[user_id],
        backref=db.backref('submitted_reports', foreign_keys=[user_id])
    )
    reviewer = db.relationship(
        'User',
        foreign_keys=[reviewed_by],
        backref=db.backref('reviewed_reports', foreign_keys=[reviewed_by])
    )
    publisher = db.relationship(
        'User',
        foreign_keys=[published_by],
        backref=db.backref('published_reports', foreign_keys=[published_by])
    )

    @property
    def field_date(self):
        """The day of the field work, under the name a site visit uses too."""
        return self.monitoring_date

class MonitoringPhoto(db.Model):
    __tablename__ = 'monitoring_photo'

    photo_id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(
        db.Integer,
        db.ForeignKey('monitoring_report.report_id'),
        nullable=False
    )
    plot_id = db.Column(
        db.Integer,
        db.ForeignKey('monitoring_plot.plot_id'),
        nullable=True
    )

    photo_url = db.Column(db.String(255), nullable=False)
    file_hash = db.Column(db.String(64), nullable=True)

    # 'plot'     - evidence for one sampling plot
    # 'boundary' - a site corner, used to build the polygon
    photo_type = db.Column(db.String(20), nullable=False, default='plot')

    # read from EXIF. Plain floats: no PostGIS needed for a single point.
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)

    date_time_taken = db.Column(db.DateTime, nullable=True)
    upload_time = db.Column(
        db.DateTime,
        nullable=False,
        default=manila_now
    )

    # validation results. Recorded, never used to block an upload.
    inside_boundary = db.Column(db.Boolean, nullable=False, default=False)
    distance_from_centroid_m = db.Column(db.Float, nullable=True)
    flags = db.Column(db.String(300), nullable=True)

class SiteVisit(db.Model):
    """
    A field officer's visit to a site made from a request, before or at
    planting (app/routes/visits.py).

    A monitoring report counts surviving seedlings, which a new site does
    not have yet. A visit checks the land instead: does it match the
    request, is ownership confirmed, can it be reached. It can also walk
    the corners for a GPS boundary, and record the seedlings actually
    planted, which later monitoring reports need for a survival rate.

    A site can have several visits (a pre-planting check, then a planting
    confirmation). Each one is reviewed by the site's CENRO. An approved
    boundary goes to the same provincial publication queue as a report's;
    a "Not suitable" finding comes with the CENRO's suggested new site.
    """
    __tablename__ = 'site_visit'

    visit_id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey('site.site_id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=False)
    visit_date = db.Column(db.Date, nullable=False)
    # VISIT_TYPES in app/routes/visits.py
    visit_type = db.Column(db.String(40), nullable=False)

    # the land check; None = not answered
    land_matches = db.Column(db.Boolean, nullable=True)
    ownership_confirmed = db.Column(db.Boolean, nullable=True)
    accessible = db.Column(db.Boolean, nullable=True)
    # 'Suitable' | 'Not suitable'
    finding = db.Column(db.String(20), nullable=False)

    # at a planting confirmation
    seedlings_planted = db.Column(db.Integer, nullable=True)
    date_planted = db.Column(db.Date, nullable=True)
    remarks = db.Column(db.Text, nullable=True)
    # required with a "Not suitable" finding; kept apart from the remarks
    unsuitable_reason = db.Column(db.Text, nullable=True)

    # boundary from GPS corner photos, as on a monitoring report
    boundary_geojson = db.Column(db.Text, nullable=True)
    captured_area_ha = db.Column(db.Float, nullable=True)
    area_difference_pct = db.Column(db.Float, nullable=True)

    # Pending | Approved | Revisit requested, set by the site's CENRO.
    # (Older 'Rejected' rows: scripts/tools/normalize_visit_status.py.)
    status = db.Column(db.String(30), nullable=False, default='Pending')
    review_note = db.Column(db.Text, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    date_reviewed = db.Column(db.DateTime, nullable=True)

    # A "Not suitable" visit, once approved: where the CENRO suggests
    # planting instead. Passed on to the requester.
    suggested_location_id = db.Column(
        db.Integer, db.ForeignKey('location.location_id'), nullable=True)
    suggestion_note = db.Column(db.Text, nullable=True)

    # Not Applicable | Pending Publication | Published | Declined, the same
    # values and the same queue as MonitoringReport.publication_status
    publication_status = db.Column(db.String(30), nullable=False,
                                   default='Not Applicable',
                                   server_default='Not Applicable')
    published_by = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    published_at = db.Column(db.DateTime, nullable=True)
    publication_note = db.Column(db.Text, nullable=True)

    submitted_at = db.Column(db.DateTime, nullable=False, default=manila_now)

    site = db.relationship('Site', backref=db.backref(
        'site_visits', order_by='SiteVisit.visit_date.desc()'))
    photos = db.relationship('SiteVisitPhoto', backref='visit', lazy=True,
                             cascade="all, delete-orphan")
    suggested_location = db.relationship('Location')
    officer = db.relationship('User', foreign_keys=[user_id])
    reviewer = db.relationship('User', foreign_keys=[reviewed_by])
    publisher = db.relationship('User', foreign_keys=[published_by])

    @property
    def field_date(self):
        """The day of the field work, under the name a report uses too."""
        return self.visit_date


class VisitAssignment(db.Model):
    """
    A CENRO admin asking one field officer to visit one site.

    This is how an officer learns about a new site: they are notified and
    emailed, and only an officer with an open assignment can record a
    visit. A site can have any number over time, one per visit.

    Open       waiting for the officer
    Done       the officer recorded visit_id
    Cancelled  the admin withdrew it, or the site was closed
    A revisit request reopens its assignment (optionally for another
    officer), so the visit is recorded again; the sent-back visit stays.
    """
    __tablename__ = 'visit_assignment'

    assignment_id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey('site.site_id'), nullable=False)
    officer_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=False)
    assigned_by = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=False)
    # VISIT_TYPES in app/services/visit_assignment.py
    visit_type = db.Column(db.String(40), nullable=False)
    target_date = db.Column(db.Date, nullable=True)
    note = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='Open')
    visit_id = db.Column(db.Integer, db.ForeignKey('site_visit.visit_id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=manila_now)

    site = db.relationship('Site', backref=db.backref(
        'visit_assignments', order_by='VisitAssignment.created_at.desc()'))
    officer = db.relationship('User', foreign_keys=[officer_id])
    assigner = db.relationship('User', foreign_keys=[assigned_by])
    visit = db.relationship('SiteVisit', foreign_keys=[visit_id])


class SiteVisitPhoto(db.Model):
    """A photo from a site visit. Same checks as MonitoringPhoto."""
    __tablename__ = 'site_visit_photo'

    photo_id = db.Column(db.Integer, primary_key=True)
    visit_id = db.Column(db.Integer, db.ForeignKey('site_visit.visit_id'), nullable=False)
    photo_url = db.Column(db.String(255), nullable=False)
    file_hash = db.Column(db.String(64), nullable=True)
    # 'site'     - the land as found
    # 'boundary' - a site corner, used to build the polygon
    photo_type = db.Column(db.String(20), nullable=False, default='site')
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    date_time_taken = db.Column(db.DateTime, nullable=True)
    upload_time = db.Column(db.DateTime, nullable=False, default=manila_now)
    inside_boundary = db.Column(db.Boolean, nullable=False, default=False)
    distance_from_centroid_m = db.Column(db.Float, nullable=True)
    flags = db.Column(db.String(300), nullable=True)


class MonitoringPlot(db.Model):
    """
    One sampling plot within a monitoring report.

    DENR assesses survival by laying out fixed-size plots across a site,
    counting surviving seedlings in each, then extrapolating to the full
    area. Storing each plot separately means the survival rate can be
    recomputed from the raw counts, and that variation between plots is
    visible rather than averaged away.
    """
    __tablename__ = 'monitoring_plot'

    plot_id = db.Column(db.Integer, primary_key=True)
    report_id = db.Column(
        db.Integer,
        db.ForeignKey('monitoring_report.report_id'),
        nullable=False
    )

    plot_number = db.Column(db.Integer, nullable=False)
    seedlings_alive = db.Column(db.Integer, nullable=False)
    plot_notes = db.Column(db.String(300), nullable=True)

    # optional GPS for the plot itself, taken from its photo
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)

    photos = db.relationship(
        'MonitoringPhoto',
        backref='plot',
        lazy=True,
        foreign_keys='MonitoringPhoto.plot_id'
    )


class SyntheticSiteArea(db.Model):
    """
    A made-up square for a site with no surveyed boundary, for the GIS map.

    The DENR workbook gives each NGP site a barangay and a hectare figure
    but no coordinates. scripts/tools/make_synthetic_areas.py draws a square
    of the site's size inside its barangay and stores it here, so the map
    can show one shape per site. Its POSITION is invented: never use it for
    a location, an area check, a survival figure or a report. The map
    labels it as synthetic. A site with a published GPS boundary gets no
    row; the map draws the real boundary instead.

    Kept apart from site, location and the monitoring tables, so making or
    deleting squares can never change a real record. Deleting a site
    deletes its square.
    """
    __tablename__ = 'synthetic_site_area'

    id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(
        db.Integer,
        db.ForeignKey('site.site_id', ondelete='CASCADE'),
        nullable=False, unique=True,
    )
    # GeoJSON Polygon, longitude first, as on Site.boundary_geojson
    geometry_geojson = db.Column(db.Text, nullable=False)
    # the area as drawn; less than the site's when it had to shrink to fit
    area_ha = db.Column(db.Float, nullable=False)
    # what had to give way to fit it, e.g. "overlaps a neighbouring site"
    placement_note = db.Column(db.String(300), nullable=True)
    is_synthetic = db.Column(db.Boolean, nullable=False, default=True,
                             server_default=db.true())
    seed = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=manila_now)

    site = db.relationship(
        'Site',
        backref=db.backref('synthetic_area', uselist=False,
                           cascade='all, delete-orphan',
                           passive_deletes=True),
    )

class Request(db.Model):
    __tablename__ = 'request'

    request_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=False
    )
    location_id = db.Column(
        db.Integer, db.ForeignKey('location.location_id'), nullable=True
    )

    request_type = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)

    # The organization the request was made for: the submitter's active
    # membership when they sent it. It stays with the request if the member
    # later leaves. NULL for requests made before this column existed.
    organization_id = db.Column(
        db.Integer, db.ForeignKey('organization.organization_id'),
        nullable=True,
    )

    # The organization's decision on the request (Pending Org Approval,
    # then Submitted, Returned or Rejected). Kept apart from review_note,
    # which is CENRO's. NULL until the organization acts.
    org_reviewed_by = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    org_reviewed_at = db.Column(db.DateTime, nullable=True)
    org_review_note = db.Column(db.Text, nullable=True)
    proposed_area_ha = db.Column(db.Float, nullable=True)
    contact_number = db.Column(db.String(30), nullable=True)
    # Required on the form since October 2026. Older requests have none,
    # so the columns stay nullable.
    contact_name = db.Column(db.String(120), nullable=True)
    contact_email = db.Column(db.String(120), nullable=True)

    # Submitted | Under Review | Approved | Rejected
    status = db.Column(db.String(30), nullable=False, default='Submitted')

    date_submitted = db.Column(
        db.DateTime,
        nullable=False,
        default=manila_now
    )
    date_reviewed = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True
    )
    review_note = db.Column(db.Text, nullable=True)

    # --- where, marked on the form map ---
    # A pin near the centre of the site, and an optional area drawn by
    # clicking its corners. boundary_geojson is a GeoJSON Polygon string,
    # longitude first. boundary_area_ha is measured from that polygon.
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    boundary_geojson = db.Column(db.Text, nullable=True)
    boundary_area_ha = db.Column(db.Float, nullable=True)

    # --- about the land ---
    land_ownership = db.Column(db.String(60), nullable=True)
    land_cover = db.Column(db.String(60), nullable=True)

    # --- seedlings needed (planning estimate) ---
    planting_density_per_ha = db.Column(db.Integer, nullable=True)
    estimated_seedlings = db.Column(db.Integer, nullable=True)

    # --- adoption ---
    # The existing site an Adoption request asks to take on. Empty for
    # every other request type. Not to be confused with Site.source_request,
    # which links a NEW site back to the request that created it.
    adopted_site_id = db.Column(
        db.Integer, db.ForeignKey('site.site_id'), nullable=True
    )
    adopted_site = db.relationship(
        'Site', foreign_keys=[adopted_site_id],
        backref=db.backref('adoption_requests', lazy=True),
    )

    location = db.relationship('Location', backref='requests')

    requester = db.relationship(
        'User',
        foreign_keys=[user_id],
        backref=db.backref('submitted_requests', foreign_keys=[user_id])
    )

    organization = db.relationship(
        'Organization',
        backref=db.backref('site_requests', lazy=True),
    )

    reviewer = db.relationship(
        'User',
        foreign_keys=[reviewed_by],
        backref=db.backref('reviewed_requests', foreign_keys=[reviewed_by])
    )

    attachments = db.relationship(
        'RequestAttachment', backref='request', lazy=True,
        cascade="all, delete-orphan"
    )

class Notification(db.Model):
    __tablename__ = 'notification'
    
    notification_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.user_id'), nullable=False)
    report_id = db.Column(db.Integer, db.ForeignKey('monitoring_report.report_id'), nullable=True)
    # set on 'Site Visit' notifications, so the row links to the visit
    visit_id = db.Column(db.Integer, db.ForeignKey('site_visit.visit_id'), nullable=True)
    # set on visit assignment notices, so the row links to the site's visits
    site_id = db.Column(db.Integer, db.ForeignKey('site.site_id'), nullable=True)
    # set on request notices, so the row links to the request's page
    request_id = db.Column(db.Integer, db.ForeignKey('request.request_id'), nullable=True)
    # set on notices about an organization application, so the row links to it
    registration_id = db.Column(
        db.Integer, db.ForeignKey('organization_registration.registration_id'),
        nullable=True)
    notification_type = db.Column(db.String(100), nullable=False)
    message = db.Column(db.Text, nullable=False)

    @validates('message')
    def _one_period(self, key, value):
        """A name that ends in a period ("Inc.") at the end of a sentence
        made "Inc..". One period is kept; a real ellipsis ("...") stays."""
        import re
        return re.sub(r'(?<!\.)\.\.(?!\.)', '.', value) if value else value

    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(
        db.DateTime,
        nullable = False,
        default = manila_now
    )

class AuditLog(db.Model):
    """
    An immutable record of consequential actions.

    Rows are written, never updated or deleted. A log that can be edited
    is not evidence of anything.

    user_id is nullable so a failed login attempt - where no user is
    established - can still be recorded.
    """
    __tablename__ = 'audit_log'

    log_id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True
    )
    username = db.Column(db.String(80), nullable=True)
    role = db.Column(db.String(20), nullable=True)
    cenro = db.Column(db.String(100), nullable=True)

    # 'login' | 'login_failed' | 'logout' | 'create_user' | 'delete_user'
    # | 'import_dataset' | 'review_request' | 'review_report'
    # | 'publish_boundary' | 'submit_report' | 'submit_request'
    # | 'cancel_request'
    action = db.Column(db.String(50), nullable=False)

    # 'users' | 'site' | 'request' | 'monitoring_report' | 'dataset'
    entity_type = db.Column(db.String(50), nullable=True)
    entity_id = db.Column(db.Integer, nullable=True)

    detail = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(45), nullable=True)

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=manila_now
    )

    actor = db.relationship('User', foreign_keys=[user_id])

class RequestAttachment(db.Model):
    """
    A document attached to a reforestation request.

    Usually a photographed or scanned letter - a barangay endorsement,
    a landowner's consent, an organisation's formal request.
    """
    __tablename__ = 'request_attachment'

    attachment_id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(
        db.Integer, db.ForeignKey('request.request_id'), nullable=False
    )

    file_url = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255), nullable=True)
    file_hash = db.Column(db.String(64), nullable=True)
    mime_type = db.Column(db.String(60), nullable=True)
    caption = db.Column(db.String(200), nullable=True)

    uploaded_at = db.Column(
        db.DateTime,
        nullable=False,
        default=manila_now
    )

class OrganizationRegistration(db.Model):
    """
    An application to register an organization, or to take over one that
    is already recorded but has no leader (claimed_organization_id).

    No Organization row is made until the CENRO approves, so a pending
    application has no invite link, members or requests. The rules are in
    app/services/org_registration.py.
    """
    __tablename__ = 'organization_registration'
    # one open application per person
    __table_args__ = (
        db.Index('ix_org_registration_cenro_status', 'cenro', 'status'),
        db.Index('uq_org_registration_open_applicant', 'applicant_id',
                 unique=True,
                 postgresql_where=db.text("status IN ('Pending', 'Returned')"),
                 sqlite_where=db.text("status IN ('Pending', 'Returned')")),
    )

    registration_id = db.Column(db.Integer, primary_key=True)
    applicant_id = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=False)

    organization_name = db.Column(db.String(150), nullable=False)
    organization_type = db.Column(db.String(100), nullable=False)
    municipality = db.Column(db.String(100), nullable=False)
    # from the municipality, never from the form
    cenro = db.Column(db.String(100), nullable=False)

    contact_name = db.Column(db.String(120), nullable=False)
    contact_number = db.Column(db.String(11), nullable=False)
    contact_email = db.Column(db.String(120), nullable=True)

    # SEC, CDA, DOLE, LGU or Other; proof_other says what "Other" is
    proof_type = db.Column(db.String(30), nullable=False)
    proof_other = db.Column(db.String(100), nullable=True)

    # The recorded organization the applicant says is theirs. NULL when
    # they are registering a new one.
    claimed_organization_id = db.Column(
        db.Integer, db.ForeignKey('organization.organization_id'),
        nullable=True)

    # Pending, Returned, Approved, Rejected or Withdrawn
    status = db.Column(db.String(20), nullable=False, default='Pending',
                       server_default='Pending')
    review_note = db.Column(db.Text, nullable=True)
    reviewed_by = db.Column(
        db.Integer, db.ForeignKey('users.user_id'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    submitted_at = db.Column(db.DateTime, nullable=False, default=manila_now)
    resubmitted_at = db.Column(db.DateTime, nullable=True)

    # The organization the applicant now leads. Set on approval.
    organization_id = db.Column(
        db.Integer, db.ForeignKey('organization.organization_id'),
        nullable=True)

    applicant = db.relationship('User', foreign_keys=[applicant_id])
    reviewer = db.relationship('User', foreign_keys=[reviewed_by])
    claimed_organization = db.relationship(
        'Organization', foreign_keys=[claimed_organization_id])
    documents = db.relationship(
        'OrganizationRegistrationDocument', backref='registration',
        lazy=True, cascade='all, delete-orphan',
        order_by='OrganizationRegistrationDocument.document_id')


class OrganizationRegistrationDocument(db.Model):
    """A proof of registration. Private: see registration.document."""
    __tablename__ = 'organization_registration_document'

    document_id = db.Column(db.Integer, primary_key=True)
    registration_id = db.Column(
        db.Integer, db.ForeignKey('organization_registration.registration_id'),
        nullable=False)
    file_url = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255), nullable=True)
    file_hash = db.Column(db.String(64), nullable=True)
    mime_type = db.Column(db.String(60), nullable=True)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=manila_now)
