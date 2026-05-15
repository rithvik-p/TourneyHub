from flask import Flask, render_template, request, redirect, url_for, jsonify, session
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3, re, random, math, uuid
from functools import wraps
from datetime import datetime

app = Flask(__name__)
app.secret_key = 'change_this_secret_key'

def get_db():
    conn = sqlite3.connect('tournament.db')
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.executescript(open('schema.sql').read())
    conn.commit()
    conn.close()

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username, email, password = request.form.get('username', '').strip(), request.form.get('email', '').strip(), request.form.get('password', '').strip()
        confirm = request.form.get('confirm', '').strip()
        error = None
        if not all([username, email, password, confirm]): error = 'All fields required'
        elif password != confirm: error = 'Passwords do not match'
        if error is None:
            conn = get_db()
            try:
                conn.execute('INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)', (username, email, generate_password_hash(password)))
                conn.commit()
                return redirect(url_for('login'))
            except sqlite3.IntegrityError:
                error = 'Username or email exists'
            finally:
                conn.close()
        return render_template('register.html', error=error)
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username, password = request.form.get('username', '').strip(), request.form.get('password', '').strip()
        conn = get_db()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()
        if user and check_password_hash(user['password_hash'], password):
            session.clear()
            session['user_id'] = user['id']
            return redirect(url_for('dashboard'))
        return render_template('login.html', error='Invalid credentials')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('home'))

@app.route('/')
def home():
    return render_template('index.html')

@app.route('/dashboard')
@login_required
def dashboard():
    conn = get_db()
    tournaments = conn.execute('SELECT * FROM tournaments WHERE user_id = ? ORDER BY created_at DESC', (session['user_id'],)).fetchall()
    total = conn.execute('SELECT COUNT(*) as c FROM matches WHERE tournament_id IN (SELECT id FROM tournaments WHERE user_id = ?)', (session['user_id'],)).fetchone()['c']
    conn.close()
    return render_template('dashboard.html', tournaments=tournaments, total_hosted=len(tournaments), total_matches=total)

@app.route('/create', methods=['GET', 'POST'])
@login_required
def create_tournament():
    if request.method == 'POST':
        name, names_raw = request.form.get('tournament_name', '').strip(), request.form.get('names', '').strip()
        if not name or not names_raw: return render_template('create-tournament.html', error='Required fields missing')
        participants = [n.strip() for n in re.split(r'[\n,]+', names_raw) if n.strip()]
        if len(participants) < 2: return render_template('create-tournament.html', error='Minimum 2 players required')
        slots = 2 ** math.ceil(math.log2(len(participants)))
        with_byes = participants + [None] * (slots - len(participants))
        random.shuffle(with_byes)
        bracket = _build_bracket(with_byes)
        for m in bracket['Round 1']:
            if (m['player1'] and not m['player2']) or (not m['player1'] and m['player2']):
                m['winner'] = m['player1'] or m['player2']
        _advance_rounds(bracket, int(math.log2(slots)))
        conn = get_db()
        tid = str(uuid.uuid4())
        conn.execute('INSERT INTO tournaments (id, user_id, name, participant_count, status, created_at) VALUES (?, ?, ?, ?, ?, ?)', (tid, session['user_id'], name, len(participants), 'ongoing', datetime.now()))
        _save_bracket(conn, tid, bracket)
        conn.commit()
        conn.close()
        return redirect(url_for('view_bracket', tournament_id=tid))
    return render_template('create-tournament.html')

@app.route('/bracket/<tournament_id>')
@login_required
def view_bracket(tournament_id):
    conn = get_db()
    t = conn.execute('SELECT * FROM tournaments WHERE id = ? AND user_id = ?', (tournament_id, session['user_id'])).fetchone()
    if not t:
        conn.close()
        return "Not found", 404
    matches = conn.execute('SELECT * FROM matches WHERE tournament_id = ? ORDER BY round_number, match_number', (tournament_id,)).fetchall()
    bracket = {}
    for m in matches:
        rn = f"Round {m['round_number']}"
        if rn not in bracket: bracket[rn] = []
        bracket[rn].append({'match_id': m['match_id'], 'player1': m['player1'], 'player2': m['player2'], 'score1': m['score1'], 'score2': m['score2'], 'winner': m['winner']})
    conn.close()
    return render_template('bracket-display.html', bracket=bracket, tournament_id=tournament_id, tournament_name=t['name'], champion=t['champion'], total_rounds=int(math.log2(2 ** math.ceil(math.log2(t['participant_count'])))))

@app.route('/api/update-score', methods=['POST'])
@login_required
def update_score():
    data = request.get_json()
    tid, mid, player, score = data['tournament_id'], data['match_id'], int(data['player_number']), int(data['score'])
    conn = get_db()
    conn.execute(f'UPDATE matches SET player{player}_score = ? WHERE id = ?', (score, mid))
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'message': 'Score updated', 'all_round_complete': False})

def _build_bracket(participants):
    bracket, r1 = {}, []
    for i in range(0, len(participants), 2):
        r1.append({'match_id': str(uuid.uuid4()), 'player1': participants[i], 'player2': participants[i+1], 'score1': 0, 'score2': 0, 'winner': None})
    bracket['Round 1'] = r1
    slots = len(participants)
    for r in range(2, int(math.log2(slots)) + 1):
        bracket[f'Round {r}'] = [{'match_id': str(uuid.uuid4()), 'player1': None, 'player2': None, 'score1': 0, 'score2': 0, 'winner': None} for _ in range(slots // (2 ** r))]
    return bracket

def _advance_rounds(bracket, total_rounds):
    for rn in range(1, total_rounds):
        crn, nrn = f'Round {rn}', f'Round {rn + 1}'
        if crn not in bracket or nrn not in bracket: continue
        if all(m.get('winner') for m in bracket[crn]):
            winners = [m['winner'] for m in bracket[crn] if m.get('winner')]
            for i, m in enumerate(bracket[nrn]):
                if i * 2 < len(winners): m['player1'] = winners[i * 2]
                if i * 2 + 1 < len(winners): m['player2'] = winners[i * 2 + 1]
                if (m['player1'] and not m['player2']) or (not m['player1'] and m['player2']):
                    m['winner'] = m['player1'] or m['player2']

def _save_bracket(conn, tid, bracket):
    for rn, matches in bracket.items():
        for mnum, m in enumerate(matches):
            conn.execute('INSERT INTO matches (id, tournament_id, match_id, round_number, match_number, player1, player2, score1, score2, winner) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (str(uuid.uuid4()), tid, m['match_id'], int(rn.split()[-1]), mnum, m['player1'], m['player2'], m['score1'], m['score2'], m['winner']))

if __name__ == '__main__':
    init_db()
    app.run(debug=True)
