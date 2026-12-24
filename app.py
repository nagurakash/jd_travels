import os, re, uuid, secrets, hashlib
from datetime import date, datetime, timedelta
from functools import wraps
import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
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

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
