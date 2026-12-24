# JD Travels - demo travel booking website (single file)
# Install: pip install flask boto3 gunicorn
# Run: set SNS_TOPIC_ARN and AWS credentials, then: python jdtravels.py
import os, re, uuid, secrets, hashlib
from datetime import date, datetime, timedelta
from functools import wraps
import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from jinja2 import DictLoader
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
REGION = os.environ.get("AWS_REGION", "ap-south-1")
TOPIC = os.environ["SNS_TOPIC_ARN"]
db = boto3.resource("dynamodb", region_name=REGION)
users, bookings = db.Table("Users"), db.Table("Bookings")
sns = boto3.client("sns", region_name=REGION)

# id: (type, name, from, to/city, price, category)
CATALOG = {
    "B1": ("bus", "Orange Travels", "Hyderabad", "Bengaluru", 1200, ""),
    "B2": ("bus", "VRL Sleeper", "Hyderabad", "Chennai", 1400, ""),
    "T1": ("train", "Vande Bharat", "Hyderabad", "Bengaluru", 1600, ""),
    "T2": ("train", "Charminar Express", "Hyderabad", "Chennai", 700, ""),
    "F1": ("flight", "IndiGo", "Hyderabad", "Bengaluru", 3500, ""),
    "F2": ("flight", "Air India", "Hyderabad", "Delhi", 5200, ""),
    "H1": ("hotel", "Taj Residency", "", "Bengaluru", 7500, "luxury"),
    "H2": ("hotel", "City Inn", "", "Bengaluru", 1500, "budget"),
    "H3": ("hotel", "Marina Grand", "", "Chennai", 6500, "luxury"),
    "H4": ("hotel", "Stay Easy", "", "Chennai", 1200, "budget"),
}
CATALOG.update({
    "C1": ("car", "Self-drive Hatchback", "", "Bengaluru", 1800, ""),
    "C2": ("car", "Self-drive SUV", "", "Chennai", 3000, ""),
    "K1": ("bike", "Scooter", "", "Bengaluru", 450, ""),
    "K2": ("bike", "Cruiser Bike", "", "Chennai", 900, ""),
})
for i, (name, src, dst, price, cat) in enumerate([
    ("Morning Express", "Hyderabad", "Bengaluru", 1000, ""), ("Night Sleeper", "Hyderabad", "Bengaluru", 1500, ""),
    ("Student Special", "Hyderabad", "Bengaluru", 850, "student"), ("Home Return", "Bengaluru", "Hyderabad", 1100, ""),
    ("Coastal Express", "Hyderabad", "Chennai", 1100, ""), ("Student Special", "Hyderabad", "Chennai", 900, "student"),
    ("Home Return", "Chennai", "Hyderabad", 1200, ""), ("City Link", "Hyderabad", "Vijayawada", 500, ""),
    ("Student Special", "Hyderabad", "Vijayawada", 400, "student"), ("Temple Route", "Hyderabad", "Tirupati", 950, "")], 3):
    CATALOG[f"B{i}"] = ("bus", name, src, dst, price, cat)

# typical student holiday windows: change to match your college calendar
HOLIDAYS = [("Summer holidays", "04-24", "06-11", 15), ("Dasara holidays", "10-01", "10-14", 15),
            ("Diwali break", "10-27", "11-02", 10), ("Semester break", "12-22", "12-31", 20),
            ("Sankranti holidays", "01-10", "01-17", 25)]

# sample data: verify before real use
TOILET = {"B2", "T1", "T2", "F1", "F2"}
WOMEN_SEATS = {"1A", "1B", "1C", "1D"}
FOOD = {"": 0, "Veg meal": 150, "Non-veg meal": 220, "Snack box": 90}
ROUTES = {
    "bengaluru": [("Kurnool", "Konda Reddy Fort", "City bus from the bus stand", "Highway veg meals", "Budget lodges near bus stand"),
                  ("Anantapur", "Lepakshi Temple", "Bus via Hindupur", "Andhra thali", "Hotels near clock tower")],
    "chennai": [("Vijayawada", "Kanaka Durga Temple", "City bus to Indrakeeladri", "Andhra meals", "Hotels near bus station"),
                ("Nellore", "Ranganatha Temple", "Local bus or auto", "Fish curry meals", "Hotels near RTC stand")],
}

app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
textract = boto3.client("textract", region_name=REGION)
# demo partner commission rates (percent)
COMMISSION = {"bus": 8, "train": 3, "flight": 4, "hotel": 15, "car": 12, "bike": 10, "food": 10}

# (name, start MM-DD, end MM-DD, percent off)
FESTIVALS = [("Christmas and New Year", "12-22", "12-31", 15), ("New Year", "01-01", "01-02", 15),
             ("Sankranti", "01-10", "01-17", 20), ("Republic Day", "01-23", "01-27", 10),
             ("Independence Day", "08-12", "08-16", 10)]

def festival(d):
    return next(((n, pc) for n, s, e, pc in FESTIVALS if s <= d[5:] <= e), ("", 0))

@app.context_processor
def offers():
    return {"festivals": FESTIVALS, "holidays": HOLIDAYS}

def clean(s):
    return re.sub(r"[^A-Z0-9]", "", s.upper())

def ref_code(email):
    return hashlib.sha256(email.encode()).hexdigest()[:8].upper()

def ratings(item):
    r = bookings.query(KeyConditionExpression=Key("email").eq(f"REVIEW#{item}"))["Items"]
    return f"{sum(x['stars'] for x in r) / len(r):.1f}/5 ({len(r)})" if r else "Not rated yet"

# generated demo listings for every city pair
CITIES = {"Hyderabad": (17.385, 78.487), "Bengaluru": (12.972, 77.595), "Chennai": (13.083, 80.270),
          "Vijayawada": (16.506, 80.648), "Tirupati": (13.629, 79.419), "Nellore": (14.443, 79.987),
          "Visakhapatnam": (17.687, 83.218), "Mumbai": (19.076, 72.877), "Delhi": (28.614, 77.209), "Goa": (15.491, 73.828)}
CATALOG.clear()
TOILET = set()
for a, (x1, y1) in CITIES.items():
    for b, (x2, y2) in CITIES.items():
        if a == b:
            continue
        km = int(((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5 * 120)
        for kind, label, base, rate, cat in [
                ("bus", "Day Seater", 100, 1.2, ""), ("bus", "AC Sleeper", 250, 1.8, ""),
                ("bus", "Student Special", 80, 1.0, "student"), ("train", "Superfast Express", 120, 0.9, ""),
                ("flight", "Economy Flight", 1800, 3.0, "")]:
            key = f"{kind[0].upper()}-{a[:4]}-{b[:4]}-{label[:2]}"
            CATALOG[key] = (kind, f"{label} ({a[:3].upper()}-{b[:3].upper()})", a, b, int(base + km * rate) // 10 * 10, cat)
            if label in ("AC Sleeper", "Superfast Express", "Economy Flight"):
                TOILET.add(key)
for n, c in enumerate(CITIES):
    for kind, label, price, cat in [("hotel", "Grand Palace", 4500, "luxury"), ("hotel", "Comfort Inn", 1100, "budget"),
                                    ("car", "Hatchback (4 seats)", 1800, ""), ("car", "Sedan (5 seats)", 2400, ""),
                                    ("car", "SUV (7 seats)", 3200, ""), ("bike", "Scooter", 400, "")]:
        CATALOG[f"{label[:2]}-{c[:4]}"] = (kind, f"{c} {label}", "", c, price + n * 70, cat)

ROUTES = {
    "Hyderabad": ["Charminar", "Golconda Fort", "Hussain Sagar"],
    "Bengaluru": ["Lalbagh Garden", "Bangalore Palace", "Cubbon Park"],
    "Chennai": ["Marina Beach", "Kapaleeshwarar Temple", "Government Museum"],
    "Vijayawada": ["Kanaka Durga Temple", "Prakasam Barrage", "Undavalli Caves"],
    "Tirupati": ["Tirumala Temple", "Kapila Theertham", "Chandragiri Fort"],
    "Nellore": ["Ranganatha Temple", "Mypadu Beach", "Nelapattu Bird Sanctuary"],
    "Visakhapatnam": ["RK Beach", "Kailasagiri", "Submarine Museum"],
    "Mumbai": ["Gateway of India", "Marine Drive", "Elephanta Caves"],
    "Delhi": ["Red Fort", "Qutub Minar", "India Gate"],
    "Goa": ["Baga Beach", "Basilica of Bom Jesus", "Fort Aguada"],
}

@app.context_processor
def streak_expiry():
    until = None
    if "email" in session:
        until = streak_state(bookings.query(KeyConditionExpression=Key("email").eq(session["email"]))["Items"])[1]
    return {"streak_until": until.strftime("%d %b %Y") if until else ""}

@app.context_processor
def city_list():
    return {"cities": list(CITIES)}

SEATS = [f"{r}{c}" for r in range(1, 9) for c in "ABCD"]

# code: (name, price multiplier, coach, berth types in one bay)
CLASSES = {"SL": ("Sleeper", 1.0, "S1", ["Lower", "Middle", "Upper"] * 2 + ["Side lower", "Side upper"]),
           "3A": ("AC 3 Tier", 2.2, "B1", ["Lower", "Middle", "Upper"] * 2 + ["Side lower", "Side upper"]),
           "2A": ("AC 2 Tier", 3.1, "A1", ["Lower", "Upper"] * 2 + ["Side lower", "Side upper"])}
BERTHS = {c: [(f"{v[2]}-{i + 1}", v[3][i % len(v[3])]) for i in range(len(v[3]) * 3)] for c, v in CLASSES.items()}
FARES = {"saver": ("Saver", 0), "flexi": ("Flexi", 600)}
LEGROOM_FEE, BAG_FEE, DRIVER_FEE = 500, 900, 900
PICKUPS = ["City centre", "Railway station", "Airport"]

def train_fare(price, cls):
    return int(price * CLASSES[cls][1]) // 10 * 10

def trip_times(key, kind, src, dst):
    """Sample timetable, the same on every visit."""
    (x1, y1), (x2, y2) = CITIES[src], CITIES[dst]
    km = ((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5 * 120
    mins = int(km / {"bus": 50, "train": 60, "flight": 600}[kind] * 60) + (45 if kind == "flight" else 20)
    start = int(hashlib.sha256(key.encode()).hexdigest(), 16) % 288 * 5
    end = start + mins
    clock = lambda m: f"{m // 60 % 24:02d}:{m % 60:02d}"
    later = end // 1440
    return dict(dep=clock(start), arr=clock(end) + (f" +{later}d" if later else ""), dur=f"{mins // 60}h {mins % 60:02d}m")

@app.before_request
def csrf():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400)

def login_required(f):
    @wraps(f)
    def wrapper(*a, **k):
        if "email" not in session:
            return redirect(url_for("login"))
        return f(*a, **k)
    return wrapper

def notify(email, subject, message):
    try:
        sns.publish(TopicArn=TOPIC, Subject=subject, Message=message,
            MessageAttributes={"email": {"DataType": "String", "StringValue": email}})
    except ClientError:
        app.logger.exception("SNS publish failed")

def valid_date(d):
    try:
        return datetime.strptime(d, "%Y-%m-%d").date() >= date.today()
    except ValueError:
        return False

@app.route("/")
def index():
    q = request.args
    kind = q.get("type", "bus")
    results = []
    if q.get("date"):
        if not valid_date(q["date"]):
            flash("Pick today or a future date.")
        else:
            for i, (t, name, src, dst, price, cat) in CATALOG.items():
                if t != kind or q.get("to", "").strip().lower() != dst.lower():
                    continue
                if t in ("hotel", "car", "bike") and q.get("category") and t == "hotel" and q.get("category") and cat != q["category"]:
                    continue
                if t in ("bus", "train", "flight") and q.get("from", "").strip().lower() != src.lower():
                    continue
                times = trip_times(i, t, src, dst) if t in ("bus", "train", "flight") else {}
                results.append(dict(id=i, name=name, price=price, cat=cat, toilet=i in TOILET, rating=ratings(i), **times))
            sort = q.get("sort", "price")
            results.sort(key=lambda r: r.get("dep", "") if sort == "time" else r["price"])
    deals = []
    for city in ["Goa", "Bengaluru", "Mumbai", "Delhi", "Chennai", "Tirupati"]:
        prices = [v[4] for v in CATALOG.values() if v[0] == kind and v[3] == city
                  and v[2] in ("Hyderabad", "") and v[5] != "student"]
        if prices:
            deals.append((city, min(prices)))
    return render_template("index.html", q=q, kind=kind, results=results, deals=deals,
                           today=date.today().isoformat())

@app.route("/plan")
def plan():
    q = request.args
    src, dst = q.get("from", "").strip().lower(), q.get("to", "").strip().lower()
    d, budget = q.get("date", ""), q.get("budget", type=int)
    trips = []
    if d and budget:
        if not valid_date(d):
            flash("Pick today or a future date.")
        else:
            for ti, t in CATALOG.items():
                if t[0] not in ("bus", "train", "flight") or t[2].lower() != src or t[3].lower() != dst:
                    continue
                for hi, h in CATALOG.items():
                    total = t[4] + h[4]
                    if h[0] == "hotel" and h[3].lower() == dst and total <= budget:
                        trips.append(dict(tid=ti, t=t, hid=hi, h=h, total=total,
                                          left=budget - total, used=total * 100 // budget))
            trips.sort(key=lambda x: x["total"])
    return render_template("plan.html", q=q, trips=trips, today=date.today().isoformat())

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        pw = request.form["password"]
        if not re.fullmatch(r"[^@\s#]+@[^@\s]+\.[^@\s]+", email) or len(pw) < 8:
            flash("Enter a valid email and a password of 8+ characters.")
        else:
            try:
                ref = request.form.get("ref", "").strip().upper()
                friend = users.get_item(Key={"email": f"REF#{ref}"}).get("Item")
                users.put_item(Item={"email": email, "password": generate_password_hash(pw), "referred": bool(friend)},
                               ConditionExpression="attribute_not_exists(email)")
            except ClientError as e:
                if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                flash("That email is already registered. Log in instead.")
            else:
                users.put_item(Item={"email": f"REF#{ref_code(email)}"})
                try:
                    # filter policy: each user receives only their own emails
                    sns.subscribe(TopicArn=TOPIC, Protocol="email", Endpoint=email,
                        Attributes={"FilterPolicy": '{"email": ["%s"]}' % email})
                    flash("Account created. Check your email to turn on booking alerts.")
                except ClientError:
                    app.logger.exception("SNS subscribe failed")
                    flash("Registered, but email alerts could not be set up.")
                return redirect(url_for("login"))
    return render_template("auth.html", title="Register")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        user = users.get_item(Key={"email": email}).get("Item")
        if user and check_password_hash(user.get("password", ""), request.form["password"]):
            session["email"] = email
            return redirect(url_for("index"))
        flash("Wrong email or password.")
    return render_template("auth.html", title="Log in")

@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))

def release(keys):
    for k in keys:
        bookings.delete_item(Key={"email": k[0], "booking_id": k[1]})

# kind: (word shown, choices)
UNITS = {"bus": ("seat", SEATS),
         "train": ("berth", [f"S{c}-{n}" for c in (1, 2) for n in range(1, 17)]),
         "flight": ("seat", [f"{r}{c}" for r in range(1, 9) for c in "ABCDEF"]),
         "hotel": ("room", [f"Room {f}0{n}" for f in (1, 2, 3) for n in range(1, 5)]),
         "car": ("car", [f"Car {n}" for n in range(1, 7)]),
         "bike": ("bike", [f"Bike {n}" for n in range(1, 9)])}

PAY_METHODS = {"upi": "UPI", "card": "Credit or debit card", "netbanking": "Net banking", "wallet": "Wallet"}

def holiday(d):
    return max(((h[3], h[0]) for h in HOLIDAYS if h[1] <= d[5:] <= h[2]), default=(0, ""))

STREAK_DAYS = 30

def streak_state(items):
    """(bookings in the current streak cycle, last day to keep it). Lapses after STREAK_DAYS without a booking."""
    count, last = 0, None
    for x in sorted((x for x in items if x["status"] == "Confirmed"), key=lambda x: x["created"]):
        day = datetime.fromisoformat(x["created"]).date()
        count = count + 1 if last and (day - last).days <= STREAK_DAYS else 1
        last = day
    if not last or (date.today() - last).days > STREAK_DAYS or count % 5 == 0:
        return 0, None
    return count % 5, last + timedelta(STREAK_DAYS)

def offer_list(email, d, price):
    """Offers for this user and travel date. pct is a percentage, flat is rupees."""
    mine = bookings.query(KeyConditionExpression=Key("email").eq(email))["Items"]
    done, _ = streak_state(mine)
    out = []
    def add(code, title, note, pct=0, flat=0, student=False):
        out.append(dict(code=code, title=title, note=note, pct=pct, flat=flat, student=student))
    fname, pc = festival(d)
    if pc:
        add("FESTIVE", f"{fname}: {pc}% off", "Applies to your travel date", pct=pc)
    if done == 4:
        add("STREAK", "Streak reward: 25% off", "This is your 5th booking", pct=25)
    if not mine and users.get_item(Key={"email": email}).get("Item", {}).get("referred"):
        add("REFERRAL", "Referral: \u20b9100 off", "Your first booking", flat=100)
    add("STUDENT10", "STUDENT10: 10% off", "Needs verified ID and roll number", pct=10, student=True)
    hp, hname = holiday(d)
    if hp:
        add("HOLIDAY", f"{hname}: {hp}% off", "Needs verified ID and roll number", pct=hp, student=True)
    return out, done

@app.route("/book/<item>", methods=["GET", "POST"])
@login_required
def book(item):
    d = request.values.get("date", "")
    if item not in CATALOG or not valid_date(d):
        abort(404)
    kind, name, src, dst, price, cat = CATALOG[item]
    lock = f"SEAT#{item}#{d}"
    if request.method == "POST":
        back = redirect(url_for("book", item=item, date=d, then=request.args.get("then")))
        seats = sorted(set(request.form.getlist("seat")))
        allowed, cls, fare_type, days, pickup, pickup_time, driver = UNITS[kind][1], "", "", 1, "", "", False
        if kind == "train":
            cls = request.form.get("cls", "")
            if cls not in CLASSES:
                abort(400)
            allowed = [x for x, _ in BERTHS[cls]]
        if kind == "flight":
            fare_type = request.form.get("fare", "saver")
            if fare_type not in FARES:
                abort(400)
        if kind == "car":
            days = request.form.get("days", type=int)
            pickup, pickup_time = request.form.get("pickup", ""), request.form.get("time", "")
            driver = request.form.get("drive") == "driver"
            if days not in range(1, 8) or pickup not in PICKUPS or not re.fullmatch(r"\d\d:\d\d", pickup_time):
                flash("Choose pickup place, time and 1 to 7 days.")
                return back
            if not driver and not request.form.get("licence"):
                flash("Self-drive needs a valid driving licence.")
                return back
            seats = []  # a car is assigned automatically
        elif not seats or len(seats) > 6 or not set(seats) <= set(allowed):
            flash(f"Select 1 to 6 {UNITS[kind][0]}s.")
            return back
        if kind == "bus" and set(seats) & WOMEN_SEATS and not request.form.get("woman"):
            flash("Row 1 is reserved for women travellers.")
            return back
        people = []
        if kind in ("bus", "train", "flight"):
            for x in seats:
                who = request.form.get(f"name_{x}", "").strip()[:60]
                age = request.form.get(f"age_{x}", type=int)
                gender = request.form.get(f"gender_{x}", "")
                if len(who) < 2 or age not in range(1, 121) or gender not in ("Female", "Male", "Other"):
                    flash("Enter name, age and gender for every traveller.")
                    return back
                people.append(dict(seat=x, name=who, age=age, gender=gender))
        dates = [(date.fromisoformat(d) + timedelta(n)).isoformat() for n in range(days)]
        if kind == "car":
            busy = set()
            for day in dates:
                r = bookings.query(KeyConditionExpression=Key("email").eq(f"SEAT#{item}#{day}"))
                busy |= {x["booking_id"] for x in r["Items"]}
            free = [c for c in allowed if c not in busy]
            if not free:
                flash("No car of this type is free for all those days.")
                return back
            seats = free[:1]
        choice = request.form.get("offer", "best")
        roll = request.form.get("roll", "").strip()
        offers_now, streak = offer_list(session["email"], d, price)
        picked = next((o for o in offers_now if o["code"] == choice), None)
        if choice not in ("best", "none") and not picked:
            flash("That offer is not available for this booking.")
            return redirect(url_for("book", item=item, date=d, then=request.args.get("then")))
        student = cat == "student" or bool(roll) or bool(picked and picked["student"])
        if student:
            u = users.get_item(Key={"email": session["email"]}).get("Item", {})
            if not u.get("roll") or clean(roll) != u["roll"] or d > f"{u['valid_till']}-06-30":
                flash("Student fares and offers need a verified, unexpired ID and the same roll number.")
                return redirect(url_for("book", item=item, date=d, then=request.args.get("then")))
        food = request.form.get("food", "") if kind in ("bus", "train", "flight") else ""
        if food not in FOOD:
            abort(400)
        if kind == "train":
            base = train_fare(price, cls) * len(seats)
        elif kind == "flight":
            legroom = sum(x[:-1] in ("1", "2") for x in seats)
            base = (price + FARES[fare_type][1]) * len(seats) + LEGROOM_FEE * legroom
        elif kind == "car":
            base = (price + (DRIVER_FEE if driver else 0)) * days
        else:
            base = price * len(seats)
        bags = sum(bool(request.form.get(f"bag_{x}")) for x in seats) if kind == "flight" else 0
        extras = FOOD[food] * len(seats) + BAG_FEE * bags
        meal = FOOD[food] * len(seats)
        info = []
        if cls:
            info.append(CLASSES[cls][0])
        if fare_type:
            info.append(f"{FARES[fare_type][0]} fare")
        if bags:
            info.append(f"{bags} extra bag(s)")
        if kind == "car":
            info += [f"{days} day(s)", f"{pickup} pickup at {pickup_time}", "With driver" if driver else "Self-drive"]
        info = ", ".join(info)
        worth = lambda o: max(base * o["pct"] // 100, min(o["flat"], base))
        if choice == "best":
            picked = max((o for o in offers_now if student or not o["student"]), key=worth, default=None)
        off = worth(picked) if picked else 0
        total = base + extras - off
        offer_name = picked["title"] if picked else ""
        if request.form.get("step") != "pay":
            return render_template("pay.html", kind=kind, name=name, route=f"{src} to {dst}" if src else dst,
                                   d=d, seats=seats, food=food, extras=extras, base=base, info=info, people=people,
                                   off=off, total=total, offer_name=offer_name, methods=PAY_METHODS,
                                   fields=[(k, v) for k, v in request.form.items(multi=True) if k not in ("csrf", "step", "method")])
        method = request.form.get("method", "")
        if method not in PAY_METHODS:
            abort(400)
        held = []
        for day in dates:
            for x in seats:
                key = f"SEAT#{item}#{day}"
                try:
                    bookings.put_item(Item={"email": key, "booking_id": x},
                        ConditionExpression="attribute_not_exists(email)")
                    held.append((key, x))
                except ClientError as e:
                    release(held)
                    if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                        raise
                    flash(f"{x} was just taken. Please try again.")
                    return back
        me = session["email"]
        gift = streak == 4
        commission = max(base - off, 0) * COMMISSION[kind] // 100 + meal * COMMISSION["food"] // 100
        b = {"gift": gift, "commission": commission, "email": session["email"], "booking_id": uuid.uuid4().hex[:10],
             "item": item, "kind": kind, "name": name,
             "route": f"{src} to {dst}" if src else dst, "date": d,
             "seats": seats, "total": total, "food": food, "discount": off, "offer": offer_name, "payment": PAY_METHODS[method],
             "info": info, "passengers": people, "locks": [list(h) for h in held],
             "status": "Confirmed", "created": datetime.now().isoformat()}
        bookings.put_item(Item=b)
        notify(b["email"], "JD Travels booking confirmed",
               f"Booking {b['booking_id']}: {name}, {b['route']}, {d}. Total Rs {b['total']}.")
        flash("DEMO booking confirmed. No real ticket or payment." + (" Streak complete: you earned a travel kit!" if gift else ""))
        nxt = request.args.get("then")
        if nxt in CATALOG and CATALOG[nxt][0] == "hotel":
            flash("Travel booked. Now confirm your hotel.")
            return redirect(url_for("book", item=nxt, date=d))
        return redirect(url_for("my_bookings", done=b["booking_id"]))
    taken = set()
    if kind != "car":
        r = bookings.query(KeyConditionExpression=Key("email").eq(lock))
        taken = {x["booking_id"] for x in r["Items"]}
    offers_now, streak = offer_list(session["email"], d, price)
    return render_template("book.html", offers=offers_now, streak=streak, cat=cat,
                           route=f"{src} to {dst}" if src else dst, kind=kind,
                           times=trip_times(item, kind, src, dst) if src else {}, classes=CLASSES, berths=BERTHS,
                           fares={c: train_fare(price, c) for c in CLASSES} if kind == "train" else {},
                           flight_fares=FARES, legroom=LEGROOM_FEE, bag=BAG_FEE, driver=DRIVER_FEE, pickups=PICKUPS, name=name, price=price,
                           d=d, word=UNITS[kind][0], seats=UNITS[kind][1], taken=taken, women=WOMEN_SEATS, food=FOOD)

@app.route("/bookings")
@login_required
def my_bookings():
    items = bookings.query(KeyConditionExpression=Key("email").eq(session["email"]))["Items"]
    items.sort(key=lambda x: x["created"], reverse=True)
    return render_template("bookings.html", items=items, code=ref_code(session["email"]), streak=streak_state(items)[0])

@app.route("/cancel/<bid>", methods=["POST"])
@login_required
def cancel(bid):
    try:
        b = bookings.update_item(Key={"email": session["email"], "booking_id": bid},
            UpdateExpression="SET #s = :c",
            ConditionExpression="#s = :ok",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "Cancelled", ":ok": "Confirmed"},
            ReturnValues="ALL_NEW")["Attributes"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        flash("That booking can't be cancelled.")
    else:
        release(b.get("locks") or [(f"SEAT#{b['item']}#{b['date']}", s) for s in b["seats"]])
        notify(b["email"], "JD Travels booking cancelled", f"Booking {bid} ({b['name']}) is cancelled.")
        flash("Booking cancelled.")
    return redirect(url_for("my_bookings"))

@app.route("/guide")
def guide():
    src = request.args.get("from", "Hyderabad")
    city = request.args.get("to", "Bengaluru")
    src = src if src in CITIES else "Hyderabad"
    city = city if city in CITIES else "Bengaluru"
    return render_template("guide.html", src=src, city=city, places=ROUTES[city])

@app.route("/rate/<bid>", methods=["POST"])
@login_required
def rate(bid):
    b = bookings.get_item(Key={"email": session["email"], "booking_id": bid}).get("Item")
    stars = request.form.get("stars", type=int)
    if not b or b["status"] != "Confirmed" or stars not in range(1, 6):
        abort(400)
    bookings.put_item(Item={"email": f"REVIEW#{b['item']}", "booking_id": session["email"], "stars": stars})
    flash("Thanks for rating.")
    return redirect(url_for("my_bookings"))

@app.route("/student", methods=["GET", "POST"])
@login_required
def student():
    if request.method == "POST":
        name, roll = clean(request.form["name"]), clean(request.form["roll"])
        card = request.files.get("card")
        try:
            out = textract.detect_document_text(Document={"Bytes": card.read()})
        except (ClientError, AttributeError):
            flash("Could not read the card. Upload a clear JPG or PNG under 5 MB.")
            return redirect(url_for("student"))
        text = " ".join(x["Text"] for x in out["Blocks"] if x["BlockType"] == "LINE")
        years = [int("20" + y[-2:]) for y in re.findall(r"20\d\d\s*[-\u2013]\s*((?:20)?\d\d)", text)]
        till = max(years, default=0)
        if (len(name) < 3 or len(roll) < 5 or name not in clean(text) or roll not in clean(text)
                or date.today() > date(till or 2000, 6, 30)):
            flash("Name, roll number or validity years did not match the card.")
        else:
            try:
                users.put_item(Item={"email": f"ROLL#{roll}", "owner": session["email"]},
                    ConditionExpression="attribute_not_exists(email) OR #o = :me",
                    ExpressionAttributeNames={"#o": "owner"},
                    ExpressionAttributeValues={":me": session["email"]})
            except ClientError:
                flash("This ID is already linked to another account.")
            else:
                users.update_item(Key={"email": session["email"]},
                    UpdateExpression="SET roll = :r, valid_till = :v",
                    ExpressionAttributeValues={":r": roll, ":v": till})
                flash(f"Student verified until June {till}.")
    return render_template("student.html")

# demo tracking: position is simulated along a straight line, not real GPS
@app.route("/track/<bid>")
@login_required
def track(bid):
    b = bookings.get_item(Key={"email": session["email"], "booking_id": bid}).get("Item")
    if not b or b["kind"] != "bus" or b["status"] != "Confirmed":
        abort(404)
    src, dst = b["route"].split(" to ")
    f = (datetime.now().timestamp() % 600) / 600
    pos = [round(x + (y - x) * f, 4) for x, y in zip(CITIES[src], CITIES[dst])]
    return render_template("track.html", b=b, lat=pos[0], lng=pos[1], done=int(f * 100))

@app.route("/offers")
def offers_page():
    return render_template("offers.html")

# ---------- HTML templates ----------
TEMPLATES = {
'_art.html': r'''{% macro art(city) %}<svg viewBox="0 0 200 120" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
{% set sky={"Goa":["#ff9a62","#ffd9a0"],"Bengaluru":["#3fae8f","#bdeccb"],"Mumbai":["#3b4a8f","#f29c8f"],"Delhi":["#d9694c","#f8cf8c"],"Chennai":["#1c86c9","#a9e2f5"],"Tirupati":["#7b56b3","#f5bfa0"]}[city] %}
<rect width="200" height="120" fill="{{sky[0]}}"/><rect y="50" width="200" height="70" fill="{{sky[1]}}" opacity=".55"/><circle cx="160" cy="30" r="14" fill="#fff3c4"/>
<g fill="#12264f" opacity=".85">
{% if city=="Goa" %}<path d="M46 120q4-40 14-60h5q-8 26-9 60zM62 60q-24-10-34 8q18-8 34-8q-12-24-32-18q20 2 32 18q8-24 30-20q-20 4-30 20q22-8 34 10q-18-12-34-10zM0 104q50-10 100 0t100 0v16H0z"/>
{% elif city=="Delhi" %}<path d="M58 120V52h16v68h-12zM106 52h-16v68h16zM58 52h48V40H58zM70 40q12-14 24 0zM128 120l6-80 5-12 5 12 6 80zM0 112h200v8H0z"/>
{% elif city=="Mumbai" %}<path d="M50 120V54h100v66h-30V90q-20-30-40 0v30zM46 54h14V40H46zM140 54h14V40h-14zM78 54q22-28 44 0zM0 112h200v8H0z"/>
{% elif city=="Chennai" %}<path d="M76 120l6-24h36l6 24zM84 96l4-20h24l4 20zM90 76l3-18h14l3 18zM94 58q6-16 12 0zM0 108q50-10 100 0t100 0v12H0z"/>
{% elif city=="Tirupati" %}<path d="M0 120L50 62l30 30 36-44 44 52 16-16 24 24v12zM98 48h36v-8H98zM104 40q12-20 24 0z"/>
{% else %}<path d="M20 120V72h24v48zM52 120V50h28v70zM88 120V80h22v40zM150 120V66h30v54zM122 120V96h8v24zM126 70a18 18 0 1 0 .1 0zM0 112h200v8H0z"/>{% endif %}</g></svg>{% endmacro %}
''',
'_car.html': r'''<div class="card" style="display:block"><h2>Seating layout</h2>
{% set n = 7 if "SUV" in name else (5 if "Sedan" in name else 4) %}
<div class="car"><div class="carrow"><i>Front passenger</i><i class="drv">Driver</i></div>
<div class="carrow">{% for x in range(2 if n==4 else 3) %}<i></i>{% endfor %}</div>
{% if n==7 %}<div class="carrow"><i></i><i></i></div>{% endif %}<div class="boot">Boot</div></div>
<p>You rent the whole car: {{n}} seats including the driver.</p></div>
<div class="card" style="display:block"><h2>Rental details</h2>
<p>₹{{price}} per day</p>
<label class="pick"><input type="radio" name="drive" value="self" checked><span><b>Self-drive</b></span></label>
<label class="pick"><input type="radio" name="drive" value="driver"><span><b>With driver</b><small>+₹{{driver}} per day</small></span></label>
<div class="person"><label>Pickup at <select name="pickup">{% for p in pickups %}<option>{{p}}</option>{% endfor %}</select></label>
<label>Time <input type="time" name="time" value="09:00" required></label>
<label>Days <input type="number" name="days" min="1" max="7" value="1" required></label></div>
<p id="lic"><label><input type="checkbox" name="licence" required> I have a valid driving licence</label></p></div>
''',
'_flight.html': r'''{% from "_seat.html" import seat, legend %}
<div class="card" style="display:block"><h2>Choose your fare</h2>
{% for k,v in flight_fares.items() %}<label class="pick"><input type="radio" name="fare" value="{{k}}" data-fee="{{v[1]}}" {{"checked" if loop.first}}><span><b>{{v[0]}}: ₹{{price+v[1]}}</b><small>{{"Lowest fare" if k=="saver" else "Higher fare for flexible plans (sample)"}}</small></span></label>{% endfor %}</div>
<div class="card" style="display:block"><h2>Select seats</h2><p>Orange seats have extra legroom (+₹{{legroom}}). A and F are window seats.</p>
{{ legend([("extra","Extra legroom")]) }}
<div class="plane"><div class="nose">✈️ Front</div><div class="cabin"><span></span>{% for c in "ABC" %}<b>{{c}}</b>{% endfor %}<span></span>{% for c in "DEF" %}<b>{{c}}</b>{% endfor %}
{% for r in range(1,9) %}<span></span>{% for c in "ABCDEF" %}{% if c=="D" %}<b class="rowno">{{r}}</b>{% endif %}{{ seat(r~c, cls="extra" if r<=2 else "", fee=legroom if r<=2 else 0, taken=taken) }}{% endfor %}{% endfor %}</div></div></div>
''',
'_seat.html': r'''{% macro seat(s, label="", cls="", fee=0, taken=(), sub="") %}<label class="st {{cls}}" title="{{s}}{{' (booked)' if s in taken}}"><input type="checkbox" name="seat" value="{{s}}" aria-label="{{s}} {{sub}}" data-fee="{{fee}}" {{"disabled data-taken" if s in taken}}><span><b>{{label or s}}</b>{% if sub %}<small>{{sub}}</small>{% endif %}</span></label>{% endmacro %}
{% macro legend(extra=()) %}<div class="legend"><span><i></i>Available</span><span><i class="sel"></i>Selected</span><span><i class="off"></i>Booked</span>{% for c,t in extra %}<span><i class="{{c}}"></i>{{t}}</span>{% endfor %}</div>{% endmacro %}
''',
'_seats.html': r'''{% from "_seat.html" import seat, legend %}
<div class="card" style="display:block"><h2>Choose your {{word}}</h2>
{% if kind=="bus" %}{{ legend([("women","Women only")]) }}
<div class="bus {{'sleeper' if 'Sleeper' in name}}"><div class="driver"><span>Entry</span><span class="wheel" title="Driver"></span></div>
{% for row in seats|batch(4) %}<div class="busrow">{% for s in row %}{% if loop.index==3 %}<span></span>{% endif %}{{ seat(s, cls="women" if s in women else "", taken=taken) }}{% endfor %}</div>{% endfor %}</div>
<p>Seats 1A to 1D are for women. <label><input type="checkbox" name="woman"> I am booking these for women travellers</label></p>
{% elif kind=="hotel" %}{{ legend() }}
{% for floor in seats|batch(4) %}<div class="floor"><p>Floor {{loop.index}}</p><div class="rooms">{% for s in floor %}{{ seat(s, label="🛏️ " ~ s.split()[1], cls="room", taken=taken, sub="Room") }}{% endfor %}</div></div>{% endfor %}
{% else %}{{ legend() }}
<div class="rooms">{% for s in seats %}{{ seat(s, label="🛵", cls="room", taken=taken, sub=s) }}{% endfor %}</div>{% endif %}</div>
''',
'_splash.html': '<div class="splash" id="splash" aria-hidden="true">\n<div class="stars"></div>\n<svg class="orbit" viewBox="0 0 320 320">\n <defs><linearGradient id="trail" x1="0" x2="1"><stop offset="0" stop-color="#f2a900" stop-opacity="0"/><stop offset="1" stop-color="#ffb37a"/></linearGradient></defs>\n <g class="globe" fill="none" stroke="#8fd0b8" stroke-width="1.2"><circle cx="160" cy="160" r="92"/><ellipse cx="160" cy="160" rx="42" ry="92"/><ellipse cx="160" cy="160" rx="72" ry="92"/><path d="M68 160H252M80 116H240M80 204H240"/></g>\n <g class="flyer"><path d="M32 160A128 128 0 0 1 160 32" fill="none" stroke="url(#trail)" stroke-width="4" stroke-linecap="round"/><path transform="translate(160 32)" fill="#fff" d="M18 0 4-3-5-17h-5l4 14-9 1-5-6h-3l3 11-3 11h3l5-6 9 1-4 14h5L4 3z"/></g>\n</svg>\n<div class="word">{% for ch in "JD Travels" %}<span class="{{\'go2\' if loop.index<3}}" style="animation-delay:{{0.5+loop.index0*0.07}}s">{{ "\\u00a0" if ch==" " else ch }}</span>{% endfor %}</div>\n<p>Your journey starts here</p><div class="load"><i></i></div></div>\n<script>try{if(sessionStorage.getItem(\'intro\'))splash.remove();else sessionStorage.setItem(\'intro\',\'1\')}catch(e){}</script>\n',
'_streak.html': r'''<div class="streak"><b>🔥 Travel streak: {{streak}} of 5</b>
<div class="stamps">{% for n in range(1,6) %}<div class="stamp {{'done' if n<=streak}}">{{ "🎁" if n==5 else ("✓" if n<=streak else n) }}</div>{% endfor %}</div>
{% if streak==4 %}Your next booking unlocks 25% off and a travel kit.{% else %}{{5-streak}} more bookings to get 25% off and a travel kit.{% endif %}<div class="expiry">{% if streak_until %}⏳ Expires on <b>{{streak_until}}</b>. Book by then to keep it.{% else %}A streak lasts 30 days from your latest booking.{% endif %}</div></div>
''',
'_train.html': r'''{% from "_seat.html" import seat, legend %}
<div class="card" style="display:block"><h2>Choose class</h2>
<div class="classes">{% for k,v in classes.items() %}<label class="pick"><input type="radio" name="cls" value="{{k}}" data-fee="{{fares[k]}}" {{"checked" if loop.first}}><span><b>{{k}} · ₹{{fares[k]}}</b><small>{{v[0]}}</small><small class="avail">{{ berths[k]|rejectattr(0,"in",taken)|list|length }} available</small></span></label>{% endfor %}</div></div>
<div class="card" style="display:block"><h2>Select berths</h2>{{ legend() }}
{% for k,list in berths.items() %}<div class="coach" data-cls="{{k}}" {{"hidden" if not loop.first}}><div class="coachbody"><div class="door">Coach {{classes[k][2]}} · Door</div>
{% for bay in list|batch(classes[k][3]|length) %}{% set half=(bay|length-2)//2 %}<div class="bay">
{% for group in [bay[:half], bay[half:half*2]] %}<div class="stack">{% for s,type in group %}{{ seat(s, label=s.split('-')[1], cls="berth", taken=taken, sub=type) }}{% endfor %}</div>{% endfor %}
<div class="aisle"></div><div class="stack side">{% for s,type in bay[half*2:] %}{{ seat(s, label=s.split('-')[1], cls="berth", taken=taken, sub=type) }}{% endfor %}</div></div>{% endfor %}
<div class="door">Door · Washroom</div></div></div>{% endfor %}</div>
''',
'auth.html': r'''{% extends "base.html" %}{% block body %}<h1>{{title}}</h1>
<form method="post"><input type="hidden" name="csrf" value="{{session.csrf}}">
<input type="email" name="email" placeholder="Email" required><br>
<input type="password" name="password" placeholder="Password" required><br>
{% if title=="Register" %}<input name="ref" placeholder="Referral code (optional)"><br>{% endif %}<button>{{title}}</button></form>{% endblock %}
''',
'base.html': r'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>JD Travels</title>
<style>
*{box-sizing:border-box}
body{margin:0;font:16px/1.5 "Segoe UI",Arial,sans-serif;background:#f6f1e7;color:#1d2b27}
nav{background:#14453a;padding:14px max(16px,calc(50% - 480px));display:flex;gap:20px;flex-wrap:wrap;align-items:center}
nav a{color:#fff;text-decoration:none}nav .logo{font-size:1.6rem;font-weight:700;margin-right:auto}
nav form{margin:0}
main{max-width:960px;margin:auto;padding:24px 16px}
h1{font-size:2rem;margin:0 0 16px}
.ticket,.card{background:#fff;border:1px solid #e3d9c4;border-radius:10px;padding:18px;margin:14px 0}
.card form,main>form{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
input,select{font:inherit;padding:11px;border:1px solid #cbbd9e;border-radius:6px;max-width:100%}
button,.go{font:inherit;font-weight:600;background:#d9482b;color:#fff;border:0;border-radius:6px;padding:11px 20px;text-decoration:none;display:inline-block;cursor:pointer}
.tabs{display:flex;flex-wrap:wrap;gap:4px;margin-bottom:14px}
.tabs a{padding:8px 16px;border-radius:20px;text-decoration:none;color:#14453a;text-transform:capitalize}
.tabs a.on{background:#14453a;color:#fff}
.row{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center}
.price{font-size:1.4rem;font-weight:700}
meter{width:100%}.seats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;width:100%}
footer{text-align:center;padding:24px 16px;color:#5f6b62;font-size:.9rem}
.top{background:#fff;box-shadow:0 2px 10px #0b1f4a1f;position:sticky;top:0;z-index:5}
.top nav{background:none;padding:10px max(16px,calc(50% - 540px));gap:6px 18px}
.top nav a{color:#1d2b27;font-weight:600}
.top nav .logo{color:#14453a;margin-right:auto;font-size:1.6rem}.logo span{color:#d9482b}
.cats{display:flex;gap:4px;order:3;width:100%;overflow-x:auto;justify-content:safe center}
.cats a{display:flex;flex-direction:column;align-items:center;min-width:76px;padding:4px 8px;border-bottom:3px solid transparent;text-transform:capitalize;font-size:.85rem}
.cats i{font-style:normal;font-size:1.5rem}
.cats a.on{color:#14453a;border-color:#d9482b}
.top .login{background:#14453a;color:#fff;padding:7px 16px;border-radius:20px}
.hero{background:linear-gradient(120deg,#0f2a24,#2c6e5b);color:#fff;padding:36px 16px 96px;text-align:center}
.hero h1{margin:0}.hero p{margin:6px 0 0;opacity:.85}
.search{max-width:960px;margin:-68px auto 0;background:#fff;border-radius:16px;box-shadow:0 10px 30px #0b1f4a33;padding:20px}
.search form{display:flex;flex-wrap:wrap;gap:10px;align-items:stretch}
.field{flex:1 1 170px;border:1px solid #ddd1b8;border-radius:10px;padding:8px 12px;font-size:.75rem;color:#5f6b62;text-transform:uppercase}
.field input,.field select{display:block;width:100%;border:0;padding:4px 0;font-weight:700;font-size:1.15rem;color:#1d2b27;background:none}
.search .swap{background:#f3ead6;color:#14453a;border-radius:50%;width:44px;height:44px;padding:0;align-self:center}
.search .find{flex:1 0 100%;font-size:1.15rem;border-radius:30px}
.strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.deal{background:#fff;border:1px solid #e3d9c4;border-left:5px solid #d9482b;border-radius:10px;padding:12px 14px;text-decoration:none;color:inherit;display:block}
.cols{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:18px;align-items:start}
.summary{position:sticky;top:150px}
.cols input[type=text],.cols select{width:100%;margin:6px 0}
.pick{display:flex;gap:10px;align-items:flex-start;border:1px solid #ddd1b8;border-radius:10px;padding:12px;margin:8px 0;cursor:pointer;background:#fff}
.pick:has(input:checked){border-color:#14453a;background:#f3ead6}
.pick small{display:block;color:#5f6b62}
.line{display:flex;justify-content:space-between;gap:10px;margin:6px 0}.save{color:#12804a}
.streak{background:linear-gradient(120deg,#3b1d77,#14453a);color:#fff;border-radius:14px;padding:18px;margin:14px 0}
.stamps{display:flex;gap:8px;margin:12px 0}
.stamp{flex:1;aspect-ratio:1;max-width:64px;border:2px dashed #ffffff80;border-radius:50%;display:grid;place-items:center;font-weight:700;font-size:1.2rem}
.stamp.done{background:#d9482b;border:2px solid #d9482b}
.times{display:flex;gap:14px;align-items:center;font-size:1.2rem}.times small{color:#5f6b62;font-size:.8rem;border-bottom:2px solid #ddd1b8;padding:0 10px}
[hidden]{display:none!important}
.cols .person select{width:auto;margin:0}
.person{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}.person b{min-width:48px}.person input[type=number]{width:90px}
.st{position:relative;display:block;cursor:pointer;text-align:center}
.st input{position:absolute;opacity:0;inset:0;width:100%;height:100%;margin:0;cursor:inherit}
.st span{display:flex;flex-direction:column;justify-content:center;align-items:center;height:44px;border:2px solid #6f8f82;border-radius:10px 10px 6px 6px;border-bottom-width:7px;background:#fff;font-size:.85rem;line-height:1.1;pointer-events:none;transition:transform .12s}
.st small{font-size:.65rem}
.st:hover input:enabled+span{transform:translateY(-2px);border-color:#14453a}
.st input:focus-visible+span{outline:3px solid #d9482b}
.st.women span,.legend i.women{border-color:#d6458b;background:#ffeaf4}
.st.extra span,.legend i.extra{border-color:#d9482b;background:#fff1e6}
.st input:checked+span,.legend i.sel{background:#12804a;border-color:#0a5c34;color:#fff}
.st input:disabled{cursor:not-allowed}
.st input:disabled+span,.legend i.off{background:#cfd5e0;border-color:#b0b9c9;color:#76819a}
.legend{display:flex;flex-wrap:wrap;gap:14px;justify-content:center;font-size:.85rem;margin:8px 0 14px}
.legend i{display:inline-block;width:18px;height:18px;border:2px solid #6f8f82;border-bottom-width:5px;border-radius:5px;vertical-align:middle;margin-right:5px;background:#fff}
.bus{max-width:300px;margin:auto;border:3px solid #a7b8ae;border-radius:36px 36px 18px 18px;background:#faf6ec;padding:14px 18px 20px}
.driver{display:flex;justify-content:space-between;align-items:center;border-bottom:2px dashed #a7b8ae;padding-bottom:10px;margin-bottom:12px;color:#5f6b62;font-size:.8rem}
.wheel{width:36px;height:36px;border:5px solid #43506b;border-radius:50%;background:radial-gradient(#43506b 25%,transparent 30%),linear-gradient(#43506b,#43506b) center/100% 3px no-repeat}
.busrow{display:grid;grid-template-columns:1fr 1fr 28px 1fr 1fr;gap:6px;margin-bottom:8px}
.sleeper .st span{height:64px;border-radius:8px}
.sleeper .st span::before{content:"";width:60%;height:9px;border-radius:4px;background:#cbbd9e;margin-bottom:8px}
.plane{max-width:440px;margin:auto;background:#faf6ec;border:3px solid #a7b8ae;border-radius:220px 220px 30px 30px;padding:0 14px 24px}
.nose{text-align:center;padding:60px 0 24px;color:#5f6b62}
.cabin{display:grid;grid-template-columns:4px repeat(3,minmax(0,1fr)) 24px repeat(3,minmax(0,1fr));gap:8px 4px;align-items:center;text-align:center}
.rowno{color:#76819a;font-size:.8rem}
.classes{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}.classes .pick{margin:0}.classes .avail{color:#12804a}
.coachbody{max-width:480px;margin:auto;border:3px solid #a7b8ae;border-radius:18px;background:#faf6ec;padding:0 12px}
.door{text-align:center;color:#5f6b62;font-size:.8rem;padding:8px}
.bay{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) 30px minmax(0,1fr);gap:8px;border-top:4px solid #a7b8ae;padding:12px 0}
.stack{display:flex;flex-direction:column-reverse;justify-content:center;gap:6px}.stack.side{gap:24px}
.aisle{background:repeating-linear-gradient(#e6ddc6 0 8px,transparent 8px 16px);border-radius:4px}
.berth span{border-radius:8px;border-bottom-width:2px;border-left-width:8px}
.floor p{margin:12px 0 4px;font-weight:600}
.rooms{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.room span{height:68px;font-size:1rem}
.car{max-width:240px;margin:auto;border:3px solid #a7b8ae;border-radius:70px 70px 30px 30px;background:#faf6ec;padding:44px 16px 14px}
.carrow{display:flex;gap:8px;margin-bottom:10px}
.carrow i{flex:1;height:54px;border:2px solid #6f8f82;border-bottom-width:8px;border-radius:12px 12px 6px 6px;background:#fff;font-style:normal;font-size:.7rem;display:grid;place-items:center;text-align:center}
.carrow i.drv{background:#e6ddc6}.boot{text-align:center;color:#76819a;font-size:.8rem;border-top:2px dashed #a7b8ae;padding-top:6px}
.splash{position:fixed;inset:0;z-index:50;display:flex;flex-direction:column;align-items:center;justify-content:center;background:radial-gradient(circle at 50% 38%,#22604f,#123a30 45%,#071712);color:#fff;pointer-events:none;animation:reveal .8s 2.6s cubic-bezier(.7,0,.2,1) forwards}
.stars{position:absolute;inset:0;background-image:radial-gradient(#fff 1px,transparent 1.5px),radial-gradient(#b8e0cf 1px,transparent 1.5px);background-size:130px 130px,70px 90px;opacity:.35;animation:drift 3.4s linear}
.orbit{width:min(70vw,300px);position:relative}
.globe{animation:zoom 1s cubic-bezier(.2,1,.3,1) both;transform-origin:160px 160px}
.flyer{transform-origin:160px 160px;animation:circle 2.4s .2s cubic-bezier(.45,.05,.35,1) both}
.word{font-size:clamp(2.8rem,11vw,5rem);font-weight:800;letter-spacing:-1px;display:flex;margin-top:-10px}
.word span{animation:rise .7s cubic-bezier(.2,1.5,.4,1) both}.word .go2{color:#f2a900;text-shadow:0 0 26px #f2a90099}
.splash p{letter-spacing:.3em;text-transform:uppercase;font-size:.75rem;opacity:0;animation:show .6s 1.3s forwards;margin:4px 0 22px}
.load{width:180px;height:3px;background:#ffffff26;border-radius:3px;overflow:hidden}.load i{display:block;height:100%;background:linear-gradient(90deg,#f2a900,#ffd1a8);transform-origin:left;animation:line 2.3s .2s both}
@keyframes circle{from{transform:rotate(-200deg)}to{transform:rotate(360deg)}}
@keyframes zoom{from{opacity:0;transform:scale(.3) rotate(-40deg)}}
@keyframes rise{from{opacity:0;transform:translateY(40px) rotateX(90deg);filter:blur(8px)}}
@keyframes drift{to{transform:translateY(-30px) scale(1.08)}}
@keyframes show{to{opacity:.85}}
@keyframes line{from{transform:scaleX(0)}}
@keyframes reveal{from{clip-path:circle(150% at 50% 50%)}to{clip-path:circle(0 at 50% 50%);visibility:hidden}}
@media(prefers-reduced-motion:reduce){.splash,.jet,.cloud{display:none}}
.hero{position:relative;overflow:hidden;padding:64px 16px 130px;background:linear-gradient(125deg,#0b231d,#14453a 55%,#2c6e5b)}
.hero h1{position:relative;font-size:clamp(1.9rem,5vw,3.1rem);letter-spacing:-.5px}.hero p{position:relative}
.hero.compact{padding:26px 16px 96px}
.scene{position:absolute;left:0;bottom:0;width:100%;height:100%}
.jet{animation:jet 14s linear infinite}.cloud{animation:cloud 22s ease-in-out infinite alternate}
@keyframes jet{from{transform:translateX(-60px)}to{transform:translateX(1260px)}}@keyframes cloud{to{transform:translateX(70px)}}
.search{position:relative;max-width:1040px}
.chips{flex:1 0 100%;display:flex;gap:8px;flex-wrap:wrap}.chips button{background:#f3ead6;color:#14453a;padding:6px 14px;border-radius:20px;font-size:.85rem}
.head{margin:34px 0 4px;font-size:1.5rem}.sub{margin:0 0 12px;color:#5f6b62}
.rail{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(220px,1fr);gap:14px;overflow-x:auto;padding:8px 0}
.promo{color:#fff;text-decoration:none;border-radius:16px;padding:18px;display:flex;flex-direction:column;gap:4px}.promo b{font-size:1.3rem}.promo small{text-transform:uppercase;letter-spacing:.12em;opacity:.85}
.promo em{font-style:normal;align-self:flex-start;border:1px dashed #fff;border-radius:6px;padding:2px 10px;font-size:.8rem;margin-top:10px}
.dests{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:16px}
.dest{background:#fff;border-radius:16px;overflow:hidden;text-decoration:none;color:inherit;box-shadow:0 4px 14px #0b1f4a1a}.dest svg{display:block;width:100%;height:150px}
.dest div{display:flex;justify-content:space-between;padding:12px 16px}.dest span{color:#d9482b;font-weight:700}
.perks{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-top:12px}.perks div{background:#fff;border-radius:14px;padding:18px;display:flex;flex-direction:column;gap:4px}.perks i{font-style:normal;font-size:2rem}.perks span{color:#5f6b62;font-size:.9rem}
.planner{display:flex;flex-wrap:wrap;gap:12px;justify-content:space-between;align-items:center;margin-top:28px;padding:24px;border-radius:16px;background:linear-gradient(120deg,#0b231d,#14453a);color:#fff;text-decoration:none}.planner span{display:block;opacity:.85}.planner em{font-style:normal;background:#d9482b;padding:10px 18px;border-radius:30px;font-weight:700}
.promo,.dest,.perks div,.result{transition:transform .2s,box-shadow .2s}.promo:hover,.dest:hover,.perks div:hover,.result:hover{transform:translateY(-4px);box-shadow:0 12px 26px #0b1f4a2e}
.badge{font-size:.75rem;background:#fff1c2;color:#8a5a00;border-radius:6px;padding:4px 10px;vertical-align:middle}
.steps{display:flex;gap:6px;list-style:none;padding:0;counter-reset:s}.steps li{flex:1;border-top:4px solid #ddd1b8;padding-top:6px;color:#5f6b62}.steps .done{border-color:#12804a}.steps .on{border-color:#d9482b;color:#1d2b27;font-weight:700}
.note{background:#fff8e1;border:1px solid #f3d98a;border-radius:10px;padding:10px 14px}
.paybox{display:grid;grid-template-columns:210px minmax(0,1fr);background:#fff;border:1px solid #e3d9c4;border-radius:14px;overflow:hidden}
.paytabs{background:#faf5ea;display:flex;flex-direction:column}.paytabs label{position:relative;cursor:pointer}.paytabs input,.tiles input{position:absolute;opacity:0}
.paytabs span{display:block;padding:15px 14px;border-left:4px solid transparent;font-weight:600}.paytabs input:checked+span{background:#fff;border-color:#d9482b;color:#14453a}
.paytabs input:focus-visible+span,.tiles input:focus-visible+span{outline:3px solid #d9482b}
.panels{padding:18px}.panels h3{margin-top:0}
.in{display:block;font-size:.8rem;color:#5f6b62;margin:10px 0}.in input{display:block;width:100%;font-size:1.05rem;color:#1d2b27}
.two{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.ghost{background:#f3ead6;color:#14453a}
.plastic{max-width:320px;border-radius:16px;padding:18px;color:#fff;background:linear-gradient(135deg,#0f2a24,#2c6e5b 60%,#d9482b);box-shadow:0 10px 24px #0b1f4a40;display:flex;flex-direction:column;gap:14px}
.plastic em{align-self:flex-end;margin-top:-34px;font-style:normal;font-weight:700;font-size:.8rem}.plastic b{font:600 1.25rem monospace;letter-spacing:1px}.plastic div{display:flex;justify-content:space-between;font-size:.8rem}
.chip{width:38px;height:28px;border-radius:6px;background:linear-gradient(135deg,#ffe59a,#c99b2e)}
.qrrow{display:flex;gap:16px;align-items:center;flex-wrap:wrap}#qr{width:150px;height:150px;border:1px solid #e3d9c4;padding:8px;border-radius:10px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:10px}.tiles label{position:relative;cursor:pointer;text-align:center}.tiles span{display:block;border:1px solid #ddd1b8;border-radius:12px;padding:14px 8px}.tiles input:checked+span{border:2px solid #14453a;background:#f3ead6}
.line>:last-child{white-space:nowrap}
.err{color:#b42318;font-weight:600;margin:10px 0 0}
dialog{border:0;border-radius:16px;padding:24px;max-width:min(360px,92vw);text-align:center;box-shadow:0 20px 60px #0007}dialog::backdrop{background:#0b231daa}
.spin{width:52px;height:52px;margin:auto;border:5px solid #e3d9c4;border-top-color:#d9482b;border-radius:50%;animation:spin .8s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}
.success{background:#fff;border-radius:18px;padding:26px;text-align:center;box-shadow:0 10px 30px #0b1f4a26;margin-bottom:20px}
.tick{width:72px;height:72px;margin:auto;border-radius:50%;background:#12804a;color:#fff;font-size:2.4rem;display:grid;place-items:center;animation:tick .6s cubic-bezier(.2,1.8,.4,1) both}@keyframes tick{from{transform:scale(0)}}
.stub{display:flex;flex-wrap:wrap;justify-content:space-around;gap:12px;border-top:2px dashed #ddd1b8;border-bottom:2px dashed #ddd1b8;padding:14px 0}.stub small{display:block;color:#5f6b62}
@media(max-width:760px){.paybox{grid-template-columns:minmax(0,1fr)}.paytabs{flex-direction:row;overflow-x:auto}.paytabs span{white-space:nowrap;border-left:0;border-bottom:4px solid transparent}}
@media(max-width:760px){.cols{grid-template-columns:minmax(0,1fr)}.summary{position:static}.top{position:static}.cats{justify-content:flex-start}}
@media print{.top,footer,.splash{display:none}}
.foot{background:#0b231d;color:#cfe0d6;margin-top:40px;text-align:left;padding:32px max(16px,calc(50% - 520px))}.foot>div{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:20px}
.foot section{display:flex;flex-direction:column;gap:6px}.foot a{color:#cfe0d6;text-decoration:none}.foot b{color:#fff}.brand{font-size:1.5rem}.brand span{color:#f2a900}.foot>p{text-align:center;border-top:1px solid #ffffff26;padding-top:14px;margin-bottom:0}
main{max-width:1072px}
/* JD Travels identity */
h1,h2,h3,.logo,.word,.sentence{font-family:Georgia,"Times New Roman",serif}
body{background:#f6f1e7 radial-gradient(#d9cdb0 1px,transparent 1px) 0 0/22px 22px}
.logo em,.brand em{font-style:normal;display:inline-block;background:#f2a900;color:#0f2a24;border-radius:8px;padding:0 8px;transform:rotate(-6deg)}
.top .logo{color:#14453a}.go,button{border-radius:999px}
.intro{max-width:1072px;margin:auto;padding:40px 16px 8px}.intro.compact{padding-top:16px}.intro.compact h1,.intro.compact .routeline,.intro.compact .kicker{display:none}
.intro h1{font-size:clamp(2.1rem,5.5vw,3.6rem);line-height:1.1;margin:0;max-width:14ch}.kicker{margin:0 0 8px;color:#d9482b;letter-spacing:.2em;text-transform:uppercase;font-size:.75rem}
.routeline{display:block;width:100%;height:60px}.routeline path{fill:none;stroke:#d9482b;stroke-width:3;stroke-dasharray:2 10;stroke-linecap:round;animation:march 1.2s linear infinite}.routeline circle{fill:#14453a}@keyframes march{to{stroke-dashoffset:-12}}
.sentence{display:flex;flex-wrap:wrap;align-items:center;gap:12px;font-size:clamp(1.35rem,3vw,2rem);background:#fffdf7;border:2px solid #14453a;border-radius:6px 40px 6px 40px;padding:24px;box-shadow:8px 8px 0 #14453a}
.sentence input,.sentence select{font:inherit;color:#d9482b;background:none;border:0;border-bottom:3px dashed #14453a;border-radius:0;padding:2px 4px;width:9.5em;max-width:100%}
.sentence .swap{font-size:1.1rem;padding:6px 12px;background:#f3ead6;color:#14453a}
.actions{flex:1 0 100%;display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-family:"Segoe UI",Arial,sans-serif}.chipbtn{background:#f3ead6;color:#14453a;font-size:.85rem;padding:7px 14px}.actions .find{margin-left:auto;font-size:1.1rem;padding:13px 28px;background:#d9482b}
.promo{border-radius:6px;position:relative;-webkit-mask:radial-gradient(circle 11px at 0 50%,#0000 98%,#000) 0 0/51% 100% no-repeat,radial-gradient(circle 11px at 100% 50%,#0000 98%,#000) 100% 0/51% 100% no-repeat;mask:radial-gradient(circle 11px at 0 50%,#0000 98%,#000) 0 0/51% 100% no-repeat,radial-gradient(circle 11px at 100% 50%,#0000 98%,#000) 100% 0/51% 100% no-repeat;padding:18px 24px}
.dests{gap:24px}.dest{background:#fffdf7;border-radius:2px;padding:10px 10px 0;border:2px dashed #cbbd9e}.dest:nth-child(odd){transform:rotate(-1.5deg)}.dest:nth-child(even){transform:rotate(1.5deg)}.dest:hover{transform:rotate(0) translateY(-4px)}.dest b{font-family:Georgia,serif;font-size:1.2rem}
.perks div{background:#fffdf7;border-radius:6px 28px 6px 28px;border:1px solid #e3d9c4}
.result{border-radius:4px;border-left:12px solid #14453a;background:#fffdf7}.result>div:last-child{border-left:2px dashed #cbbd9e;padding-left:18px}
.expiry{margin-top:10px;padding-top:8px;border-top:1px dashed #ffffff66;font-size:.9rem}
.streak{background:#14453a}
@media(min-width:900px){
body{padding-left:220px}
.top{position:fixed;inset:0 auto 0 0;width:220px;overflow-y:auto;background:#0f2a24;box-shadow:none}
.top nav{flex-direction:column;flex-wrap:nowrap;align-items:stretch;padding:22px 14px;gap:14px;min-height:100%}
.top nav a,.top nav .logo{color:#f6f1e7}.top .logo{order:-2;margin:0 0 8px;font-size:1.5rem}
.cats{order:-1;flex-direction:column;width:auto;overflow:visible;border-bottom:1px solid #ffffff26;padding-bottom:12px}
.cats a{flex-direction:row;gap:12px;border:0;border-radius:999px;padding:6px 14px;font-size:1rem}.cats a.on{background:#f2a900;color:#0f2a24}.cats i{font-size:1.2rem}
.top .login{background:#d9482b;text-align:center}.top form button{width:100%}
.summary{top:20px}}
@media(max-width:600px){.result>div:last-child{border-left:0;padding-left:0}.sentence input,.sentence select{width:100%}.actions .find{margin:0;width:100%}}
@media print{body{padding:0}}
</style></head><body>
{% include "_splash.html" %}
<header class="top"><nav><a class="logo" href="/"><em>JD</em> Travels</a><a href="/plan">Trip planner</a><a href="/guide">Route guide</a><a href="/offers">Offers</a>
{% if session.email %}<a href="/bookings">My bookings</a><a href="/student">Student ID</a>
<form method="post" action="/logout"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>Log out</button></form>
{% else %}<a class="login" href="/login">Log in</a><a href="/register">Sign up</a>{% endif %}
<div class="cats">{% for t,icon in [("bus","🚌"),("train","🚆"),("flight","✈️"),("hotel","🏨"),("car","🚗"),("bike","🛵")] %}<a href="/?type={{t}}" class="{{'on' if request.path=='/' and request.args.get('type','bus')==t}}"><i>{{icon}}</i>{{ {"bus":"buses"}.get(t, t ~ "s") }}</a>{% endfor %}</div></nav></header>
{% block hero %}{% endblock %}
<main>{% for m in get_flashed_messages() %}<p class="ticket">{{m}}</p>{% endfor %}
{% block body %}{% endblock %}</main>
<footer class="foot"><div><section><b class="brand"><em>JD</em> Travels</b><p>Book journeys, stays and rides.</p></section>
<section><b>Book</b><a href="/?type=flight">Flights</a><a href="/?type=train">Trains</a><a href="/?type=bus">Buses</a><a href="/?type=hotel">Hotels</a></section>
<section><b>Explore</b><a href="/plan">Trip planner</a><a href="/guide">Route guide</a><a href="/offers">Offers</a></section>
<section><b>Safety</b><span>Emergency 112</span><span>Women helpline 181</span></section></div>
<p>Demo website with sample listings. No real tickets or payments.</p></footer></body></html>
''',
'book.html': r'''{% extends "base.html" %}{% block body %}<h1>{{name}}</h1><p>{{route}}, {{d}}{% if times %}, {{times.dep}} → {{times.arr}} ({{times.dur}}){% endif %}</p>
<form method="post" id="bf" style="display:block"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="date" value="{{d}}">
<div class="cols"><div>
{% include "_" ~ (kind if kind in ["train","flight","car"] else "seats") ~ ".html" %}
{% if kind in ["bus","train","flight"] %}<div class="card" style="display:block"><h2>Traveller details</h2><div id="people"></div>
<select name="food">{% for f,c in food.items() %}<option value="{{f}}" data-cost="{{c}}">{{f or "No food"}} (₹{{c}} per traveller)</option>{% endfor %}</select></div>{% endif %}
<div class="card" style="display:block"><h2>Offers</h2><p>One offer per booking.</p>
<label class="pick"><input type="radio" name="offer" value="best" checked><span><b>Best offer for me</b><small>We apply the biggest discount you qualify for</small></span></label>
{% for o in offers %}<label class="pick"><input type="radio" name="offer" value="{{o.code}}" data-pct="{{o.pct}}" data-flat="{{o.flat}}" data-student="{{1 if o.student else 0}}"><span><b>{{o.title}}</b><small>{{o.note}}</small></span></label>{% endfor %}
<label class="pick"><input type="radio" name="offer" value="none"><span><b>No offer</b></span></label>
<input type="text" name="roll" placeholder="Roll number (for student offers{{' and fare' if cat=='student'}})" {{"required" if cat=="student"}}>
<a href="/student">Verify your student ID</a></div></div>
<aside class="summary"><div class="card" style="display:block"><h2>Price summary</h2>
<div class="line"><span>Fare (<span id="n">0</span>)</span><span id="base">₹0</span></div>
<div class="line"><span>Add-ons</span><span id="meal">₹0</span></div>
<div class="line save"><span>Discount</span><span id="off">₹0</span></div><hr>
<div class="line price"><span>Total</span><span id="total">₹0</span></div>
<p id="chosen"></p>
<button id="go" style="width:100%">Continue to payment</button></div>
{% include "_streak.html" %}</aside></div></form>
<script>
const f=document.getElementById('bf'),kind={{kind|tojson}},price={{price|int}},BAG={{bag}},DRIVER={{driver}},
 put=(i,v)=>document.getElementById(i).textContent=v, saved={};
function people(seats){
 const box=document.getElementById('people'); if(!box) return;
 const ids=seats.map(s=>s.value);
 if(box.dataset.ids===ids.join()) return;
 box.querySelectorAll('input,select').forEach(e=>saved[e.name]=e.type==='checkbox'?e.checked:e.value);
 box.dataset.ids=ids.join();
 box.innerHTML=ids.map(x=>`<div class="person"><b>${x}</b><input name="name_${x}" placeholder="Full name" minlength="2" maxlength="60" required><input type="number" name="age_${x}" placeholder="Age" min="1" max="120" required><select name="gender_${x}" required><option value="">Gender</option><option>Female</option><option>Male</option><option>Other</option></select>${kind==='flight'?`<label><input type="checkbox" name="bag_${x}"> 15 kg extra bag ₹${BAG}</label>`:''}</div>`).join('')||'<p>Select a seat to add travellers.</p>';
 box.querySelectorAll('input,select').forEach(e=>{if(e.name in saved){e.type==='checkbox'?e.checked=saved[e.name]:e.value=saved[e.name];}});
}
function calc(){
 if(kind==='train'){ const c=f.querySelector('[name=cls]:checked').value;
  f.querySelectorAll('.coach').forEach(d=>{d.hidden=d.dataset.cls!==c; if(d.hidden) d.querySelectorAll('input').forEach(i=>i.checked=false);}); }
 const seats=[...f.querySelectorAll('[name=seat]:checked')];
 if(kind!=='car') f.querySelectorAll('[name=seat]').forEach(i=>i.disabled=i.hasAttribute('data-taken')||(seats.length>=6&&!i.checked));
 people(seats);
 document.getElementById('chosen').textContent=seats.length?'Selected: '+seats.map(s=>s.value).join(', '):'';
 let n=seats.length, base=0;
 if(kind==='car'){ n=+f.days.value||0; base=n*(price+(f.drive.value==='driver'?DRIVER:0));
  document.getElementById('lic').hidden=f.drive.value==='driver'; f.licence.required=f.drive.value!=='driver'; }
 else if(kind==='flight') base=seats.reduce((t,s)=>t+price+ +s.dataset.fee+ +f.querySelector('[name=fare]:checked').dataset.fee,0);
 else if(kind==='train') base=n*+f.querySelector('[name=cls]:checked').dataset.fee;
 else base=n*price;
 let meal=n*(f.food?+f.food.selectedOptions[0].dataset.cost:0)+BAG*f.querySelectorAll('[name^=bag_]:checked').length;
 const worth=r=>Math.max(Math.floor(base*r.dataset.pct/100),Math.min(+r.dataset.flat,base));
 const all=[...f.querySelectorAll('[data-pct]')], sel=f.querySelector('[name=offer]:checked');
 let off=0;
 if(sel.value==='best') off=Math.max(0,...all.filter(r=>r.dataset.student==='0'||f.roll.value.trim()).map(worth));
 else if(sel.dataset.pct!==undefined) off=worth(sel);
 put('n',kind==='car'?n+' day(s)':n);put('base','₹'+base);put('meal','₹'+meal);put('off','−₹'+off);put('total','₹'+(base+meal-off));
 document.getElementById('go').disabled=!n;
}
f.addEventListener('input',calc);f.addEventListener('change',calc);window.addEventListener('pageshow',calc);calc();
</script>{% endblock %}
''',
'bookings.html': r'''{% extends "base.html" %}{% block body %}{% for b in items if b.booking_id==request.args.get("done") and b.status=="Confirmed" %}<div class="success"><div class="tick">✓</div><h2>Booking confirmed</h2><p>{{b.name}} · {{b.route}} · {{b.date}}</p>
<div class="stub"><div><small>Booking ID</small><b>{{b.booking_id}}</b></div><div><small>{{"Seats" if b.kind in ["bus","train","flight"] else "Reserved"}}</small><b>{{b.seats|join(", ")}}</b></div><div><small>Paid (demo)</small><b>₹{{b.total}}</b></div></div>
<p><small>Demo ticket. Not valid for travel.</small></p><button type="button" onclick="print()">Print ticket</button></div>{% endfor %}
<h1>My bookings</h1><p>Your referral code: <b>{{code}}</b></p>{% include "_streak.html" %}{% for b in items %}<div class="ticket"><span class="price">DEMO TICKET</span><br><b>{{b.name}}</b> ({{b.status}})<br>{{b.route}}, {{b.date}} {{b.seats|join(", ")}}{% if b.info %}<br>{{b.info}}{% endif %}{% for x in b.passengers or [] %}<br>{{x.seat}}: {{x.name}}, {{x.age}}, {{x.gender}}{% endfor %}<br>Rs {{b.total}}, ID {{b.booking_id}}{% if b.food %}, {{b.food}}{% endif %}{% if b.discount %}, saved Rs {{b.discount}}{% if b.offer %} with {{b.offer}}{% endif %}{% endif %}{% if b.payment %}<br>Paid by {{b.payment}} (demo){% endif %}
{% if b.status=="Confirmed" %}{% if b.kind=="bus" %}<p><a class="go" href="{{url_for('track',bid=b.booking_id)}}">Track bus</a></p>{% endif %}<form method="post" action="{{url_for('cancel',bid=b.booking_id)}}"><input type="hidden" name="csrf" value="{{session.csrf}}"><button>Cancel booking</button></form><form method="post" action="{{url_for('rate',bid=b.booking_id)}}"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="number" name="stars" min="1" max="5" placeholder="1 to 5" required><button>Rate</button></form>{% endif %}</div>
{% else %}<p>No bookings yet. <a href="/">Search for a trip</a>.</p>{% endfor %}{% endblock %}
''',
'guide.html': r'''{% extends "base.html" %}{% block body %}<h1>Route guide</h1>
<div class="card"><form><select name="from">{% for c in cities %}<option {{"selected" if c==src}}>{{c}}</option>{% endfor %}</select>
<select name="to">{% for c in cities %}<option {{"selected" if c==city}}>{{c}}</option>{% endfor %}</select><button>Show route</button></form></div>
<p><a class="go" target="_blank" rel="noopener" href="https://www.google.com/maps/dir/?api=1&origin={{src}}&destination={{city}}">Open route in Google Maps</a></p>
<iframe title="Map" width="100%" height="300" src="https://maps.google.com/maps?q={{city}}&z=11&output=embed"></iframe>
<h2>Places to see in {{city}}</h2>
{% for s in places %}<div class="ticket row"><b>{{s}}</b><a href="https://www.google.com/maps/search/?api=1&query={{(s ~ ' ' ~ city)|urlencode}}" target="_blank" rel="noopener">View on map</a></div>{% endfor %}{% endblock %}
''',
'index.html': r'''{% extends "base.html" %}{% from "_art.html" import art %}
{% block hero %}<div class="intro {{'compact' if results or q.get('to')}}">
<p class="kicker">JD Travels · {{today}}</p><h1>Where is your story going next?</h1>
<svg class="routeline" viewBox="0 0 800 70" aria-hidden="true"><path d="M10 50C150 -5 260 80 400 35S650 0 790 40"/><circle cx="10" cy="50" r="7"/><circle cx="790" cy="40" r="7"/></svg>
<form class="sentence"><input type="hidden" name="type" value="{{kind}}">
<span>I want {{ {"bus":"a bus","train":"a train","flight":"a flight","hotel":"a stay","car":"a car","bike":"a bike"}[kind] }}</span>
{% if kind in ["bus","train","flight"] %}<span>from</span><input id="from" name="from" list="cities" placeholder="which city?" aria-label="From" value="{{q.get('from','')}}" required>
<button type="button" class="swap" aria-label="Swap cities" onclick="[from.value,to.value]=[to.value,from.value]">⇄</button><span>to</span>{% else %}<span>in</span>{% endif %}
<input id="to" name="to" list="cities" placeholder="which city?" aria-label="{{'To' if kind in ['bus','train','flight'] else 'City'}}" value="{{q.get('to','')}}" required>
<span>on</span><input id="date" type="date" name="date" aria-label="Date" min="{{today}}" value="{{q.get('date', today)}}" required>
{% if kind=="hotel" %}<span>and I like</span><select name="category" aria-label="Category"><option value="">any hotel</option>{% for c in ["luxury","budget"] %}<option {{"selected" if q.get("category")==c}}>{{c}}</option>{% endfor %}</select>{% endif %}
<div class="actions">{% for label,n in [("Today",0),("Tomorrow",1),("Next week",7)] %}<button type="button" class="chipbtn" data-days="{{n}}">{{label}}</button>{% endfor %}<button class="find">Find my {{ {"hotel":"stay"}.get(kind,"ride") }} →</button></div></form>
<datalist id="cities">{% for c in cities %}<option>{{c}}</option>{% endfor %}</datalist></div>
<script>document.querySelectorAll('[data-days]').forEach(b=>b.onclick=()=>{const d=new Date('{{today}}T00:00:00Z');d.setUTCDate(d.getUTCDate()+ +b.dataset.days);document.getElementById('date').value=d.toISOString().slice(0,10)});</script>{% endblock %}
{% block body %}
{% if results %}<div class="tabs">{% set args=q.to_dict() %}<b>Sort:</b>{% for k,label in [("price","Cheapest"),("time","Earliest")] if k=="price" or results[0].dep %}{% set _=args.update({"sort":k}) %}<a href="{{url_for('index',**args)}}" class="{{'on' if q.get('sort','price')==k}}">{{label}}</a>{% endfor %}</div>{% endif %}
{% for r in results %}<div class="ticket row result"><div><b>{{r.name}}</b><br>⭐ {{r.rating}}{% if r.toilet %}, onboard toilet{% endif %}{% if r.cat %}, {{"verified students only" if r.cat=="student" else r.cat}}{% endif %}</div>
{% if r.dep %}<div class="times"><b>{{r.dep}}</b><small>{{r.dur}}</small><b>{{r.arr}}</b></div>{% endif %}
<div><span class="price">₹{{r.price}}</span>{{" onwards" if kind in ["train","flight"]}}{{" /day" if kind in ["car","bike"]}} <a class="go" href="{{url_for('book',item=r.id,date=q.date)}}">{{ {"train":"Choose class","flight":"Select seats","car":"Rent"}.get(kind,"Book now") }}</a></div></div>
{% else %}{% if q.date %}<p>No results. Try another city or date.</p>{% else %}
<h2 class="head">Your coupon book</h2><div class="rail">
{% for tag,title,text,code,color in [("Festive","Up to 20% off","On festival travel dates","Auto applied","#c2410c,#f59e0b"),("Student","Up to 25% off","Holiday fares with a verified ID","STUDENT10","#5b21b6,#2563eb"),("Streak","25% off + travel kit","Every 5th booking, 30-day streak","Auto applied","#0f766e,#22c55e"),("Referral","₹100 off","A friend's first booking","Share your code","#9d174d,#f43f5e")] %}
<a class="promo" href="/offers" style="background:linear-gradient(135deg,{{color}})"><small>{{tag}}</small><b>{{title}}</b><span>{{text}}</span><em>{{code}}</em></a>{% endfor %}</div>
<h2 class="head">Postcards from here</h2><p class="sub">{{ {"bus":"Buses","train":"Trains","flight":"Flights","hotel":"Stays","car":"Car rentals","bike":"Bike rentals"}[kind] }}{{" from Hyderabad" if kind in ["bus","train","flight"]}}</p>
<div class="dests">{% for c,price in deals %}<a class="dest" href="{{url_for('index',type=kind,to=c,date=today,**({'from':'Hyderabad'} if kind in ['bus','train','flight'] else {}))}}">{{art(c)}}<div><b>{{c}}</b><span>from ₹{{price}}</span></div></a>{% endfor %}</div>
<h2 class="head">Why JD Travels</h2><div class="perks">
{% for icon,title,text in [("💺","Pick your exact seat","Live seat maps for bus, train and flight"),("🎟️","Offers at checkout","See every discount before you pay"),("🗺️","Plan within budget","Trip planner pairs travel with a stay"),("🛡️","Travel safely","Women-only bus seats and helplines")] %}<div><i>{{icon}}</i><b>{{title}}</b><span>{{text}}</span></div>{% endfor %}</div>
<a class="planner" href="/plan"><div><b>Have a budget in mind?</b><span>Tell us the amount and we will build the trip.</span></div><em>Open trip planner →</em></a>
{% endif %}{% endfor %}{% endblock %}
''',
'offers.html': r'''{% extends "base.html" %}{% block body %}<h1>Offers</h1><p>Based on your travel date. Choose one offer on the booking page.</p>
<div class="ticket"><h2>Festival offers</h2>{% for f in festivals %}<div class="row"><span>{{f[0]}} ({{f[1]}} to {{f[2]}})</span><b>{{f[3]}}% off</b></div>{% endfor %}</div>
<div class="ticket"><h2>Student holiday offers</h2><p>Needs a verified student ID. Dates are month-day.</p>{% for h in holidays %}<div class="row"><span>{{h[0]}} ({{h[1]}} to {{h[2]}})</span><b>{{h[3]}}% off</b></div>{% endfor %}</div>
<div class="ticket"><h2>More ways to save</h2>Code STUDENT10 for 10% off with a verified ID.<br>Every 5th booking: 25% off and a gift. A streak expires 30 days after your latest booking.<br>Referred friends get ₹100 off their first booking.</div>{% endblock %}
''',
'pay.html': '{% extends "base.html" %}{% block body %}<h1>Secure checkout <span class="badge">TEST MODE</span></h1>\n<ol class="steps"><li class="done">Select</li><li class="on">Payment</li><li>Ticket</li></ol>\n<form method="post" id="pf" style="display:block"><input type="hidden" name="csrf" value="{{session.csrf}}"><input type="hidden" name="step" value="pay">\n{% for k,v in fields %}<input type="hidden" name="{{k}}" value="{{v}}">{% endfor %}\n<div class="cols"><div>\n<p class="note"><b>Demo payment.</b> No money moves. Never enter real card, UPI or bank details.</p>\n<div class="paybox"><div class="paytabs">{% for k,v in methods.items() %}<label><input type="radio" name="method" value="{{k}}" {{"checked" if loop.first}}><span>{{ {"upi":"📱","card":"💳","netbanking":"🏦","wallet":"👛"}[k] }} {{v}}</span></label>{% endfor %}</div>\n<div class="panels">\n<section data-m="upi"><h3>Scan and pay</h3><div class="qrrow"><svg id="qr" viewBox="0 0 29 29" role="img" aria-label="Sample QR pattern, not scannable"></svg><div>Sample QR, not scannable.<br><small>Or use the demo UPI ID below.</small></div></div>\n<label class="in">UPI ID<input id="upi" placeholder="demo@jdtravels" autocomplete="off"></label><button type="button" class="ghost" data-fill="upi">Use demo UPI ID</button></section>\n<section data-m="card" hidden><h3>Credit or debit card</h3>\n<div class="plastic"><span class="chip"></span><em>TEST CARD</em><b id="pn">•••• •••• •••• ••••</b><div><span id="ph">CARD HOLDER</span><span id="pe">MM/YY</span></div></div>\n<label class="in">Card number<input id="cn" inputmode="numeric" maxlength="19" placeholder="4111 1111 1111 1111" autocomplete="off"></label>\n<label class="in">Name on card<input id="ch" maxlength="26" placeholder="Demo Traveller" autocomplete="off"></label>\n<div class="two"><label class="in">Expiry<input id="ce" maxlength="5" placeholder="12/30" autocomplete="off"></label><label class="in">CVV<input id="cv" type="password" maxlength="3" placeholder="123" autocomplete="off"></label></div>\n<button type="button" class="ghost" data-fill="card">Fill test card</button></section>\n<section data-m="netbanking" hidden><h3>Choose a demo bank</h3><div class="tiles">{% for b in ["Demo National","Sample City","Test Federal","Mock Union","Trial Coastal","Practice Rural"] %}<label><input type="radio" name="_bank" form="none" {{"checked" if loop.first}}><span>🏦<br>{{b}} Bank</span></label>{% endfor %}</div></section>\n<section data-m="wallet" hidden><h3>Choose a demo wallet</h3><div class="tiles">{% for w in ["GoWallet","TripCash","SamplePay"] %}<label><input type="radio" name="_wallet" form="none" {{"checked" if loop.first}}><span>👛<br>{{w}}</span></label>{% endfor %}</div></section>\n<p class="err" id="err" role="alert"></p></div></div></div>\n<aside class="summary"><div class="card" style="display:block"><h2>{{name}}</h2><p>{{route}}, {{d}}{% if info %}<br>{{info}}{% endif %}{% if food %}<br>{{food}}{% endif %}{% if seats and not people %}<br>{{seats|join(", ")}}{% endif %}</p>\n{% for x in people %}<div class="line"><span>{{x.name}}, {{x.age}}</span><b>{{x.seat}}</b></div>{% endfor %}\n<div class="line"><span>Fare</span><span>₹{{base}}</span></div><div class="line"><span>Add-ons</span><span>₹{{extras}}</span></div>\n<div class="line save"><span>{{offer_name or "Discount"}}</span><span>−₹{{off}}</span></div><hr>\n<div class="line price"><span>Total</span><span>₹{{total}}</span></div>\n<button id="paybtn" style="width:100%">Pay ₹{{total}} (demo)</button>\n<p><a href="javascript:history.back()">Change booking details</a></p></div></aside></div></form>\n<dialog id="otp"><h3>Demo verification</h3><p>Your test OTP is <b>123456</b>. No message is sent.</p><input id="code" inputmode="numeric" maxlength="6" placeholder="Enter OTP" autocomplete="off"><p class="err" id="oerr"></p><button type="button" id="ok">Verify and pay</button> <button type="button" class="ghost" id="no">Cancel</button></dialog>\n<dialog id="wait"><div class="spin"></div><p>Processing demo payment…</p></dialog>\n<script>\nconst $=i=>document.getElementById(i),pf=$(\'pf\'),method=()=>pf.querySelector(\'[name=method]:checked\').value;\nfunction panel(){document.querySelectorAll(\'[data-m]\').forEach(s=>s.hidden=s.dataset.m!==method());$(\'err\').textContent=\'\';}\npf.addEventListener(\'change\',panel);panel();\nfunction card(){$(\'pn\').textContent=$(\'cn\').value||\'•••• •••• •••• ••••\';$(\'ph\').textContent=$(\'ch\').value.toUpperCase()||\'CARD HOLDER\';$(\'pe\').textContent=$(\'ce\').value||\'MM/YY\';}\n$(\'cn\').oninput=e=>{e.target.value=e.target.value.replace(/\\D/g,\'\').slice(0,16).replace(/(.{4})(?=.)/g,\'$1 \');card()};\n$(\'ch\').oninput=card;$(\'ce\').oninput=e=>{e.target.value=e.target.value.replace(/\\D/g,\'\').slice(0,4).replace(/(..)(?=.)/,\'$1/\');card()};\ndocument.querySelectorAll(\'[data-fill]\').forEach(b=>b.onclick=()=>{if(b.dataset.fill===\'upi\')$(\'upi\').value=\'demo@jdtravels\';else{$(\'cn\').value=\'4111 1111 1111 1111\';$(\'ch\').value=\'Demo Traveller\';$(\'ce\').value=\'12/30\';$(\'cv\').value=\'123\';card()}$(\'err\').textContent=\'\';});\nfunction go(){$(\'wait\').showModal();setTimeout(()=>pf.submit(),1600);}\npf.addEventListener(\'submit\',e=>{e.preventDefault();const m=method();let msg=\'\';\n if(m===\'upi\'&&$(\'upi\').value.trim()!==\'demo@jdtravels\')msg=\'This demo accepts only demo@jdtravels.\';\n if(m===\'card\'&&($(\'cn\').value!==\'4111 1111 1111 1111\'||!$(\'ch\').value.trim()||!/^(0[1-9]|1[0-2])\\/\\d\\d$/.test($(\'ce\').value)||!/^\\d{3}$/.test($(\'cv\').value)))msg=\'Use the test card only: press "Fill test card".\';\n $(\'err\').textContent=msg;if(msg)return;\n if(m===\'card\'){$(\'code\').value=\'\';$(\'oerr\').textContent=\'\';$(\'otp\').showModal()}else go();});\n$(\'ok\').onclick=()=>{if($(\'code\').value===\'123456\'){$(\'otp\').close();go()}else $(\'oerr\').textContent=\'Enter 123456.\'};\n$(\'no\').onclick=()=>$(\'otp\').close();\nwindow.addEventListener(\'pageshow\',()=>$(\'wait\').close());\nlet seed=7,q=\'\';const rnd=()=>(seed=seed*48271%2147483647)/2147483647;\nfor(let y=0;y<29;y++)for(let x=0;x<29;x++)if(rnd()>.55&&!(x>8&&x<20&&y>11&&y<17))q+=`M${x} ${y}h1v1h-1z`;\n$(\'qr\').innerHTML=`<path d="${q}" fill="#1d2b27"/><rect x="8" y="11" width="13" height="7" fill="#fff"/><text x="14.5" y="16" font-size="4" text-anchor="middle" font-weight="700" fill="#d9482b">DEMO</text>`;\n</script>{% endblock %}\n',
'plan.html': r'''{% extends "base.html" %}{% block body %}<h1>What can your budget do?</h1>
<form><input name="from" placeholder="From" value="{{q.get('from','')}}" required>
<input name="to" placeholder="To" value="{{q.get('to','')}}" required>
<input type="date" name="date" min="{{today}}" value="{{q.get('date','')}}" required>
<input type="number" name="budget" min="1" placeholder="Budget in Rs" value="{{q.get('budget','')}}" required>
<button>Build my trips</button></form>
<p>Try Hyderabad to Bengaluru with Rs 5000. Prices cover one traveller and one night.</p>
{% for x in trips %}<div class="ticket"><b>{{x.t[1]}}</b> ({{x.t[0]}}) Rs {{x.t[4]}}<br><b>{{x.h[1]}}</b> ({{x.h[5]}}) Rs {{x.h[4]}}
<meter min="0" max="100" value="{{x.used}}"></meter>
Total Rs {{x.total}}, Rs {{x.left}} left<br>
<a class="go" href="{{url_for('book',item=x.tid,date=q.date,then=x.hid)}}">Book this trip</a></div>
{% else %}{% if q.budget %}<p>No trip fits. Raise the budget or check the city names.</p>{% endif %}{% endfor %}{% endblock %}
''',
'student.html': r'''{% extends "base.html" %}{% block body %}<h1>Verify student ID</h1>
<form method="post" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{session.csrf}}">
<input name="name" placeholder="Name as on card" required><br><input name="roll" placeholder="Roll number" required><br>
<input type="file" name="card" accept="image/jpeg,image/png" required><br><button>Verify card</button></form>
<p>The card must show your name, roll number and course years, such as 2023-2027. The photo is read once and not saved.</p>{% endblock %}
''',
'track.html': r'''{% extends "base.html" %}{% block body %}<meta http-equiv="refresh" content="15">
<h1>{{b.name}}</h1><p>{{b.route}}: {{done}}% of the way. Simulated demo position, not live GPS.</p>
<meter min="0" max="100" value="{{done}}"></meter>
<iframe title="Bus position" width="100%" height="320" src="https://maps.google.com/maps?q={{lat}},{{lng}}&z=8&output=embed"></iframe>{% endblock %}
''',
}
app.jinja_loader = DictLoader(TEMPLATES)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
