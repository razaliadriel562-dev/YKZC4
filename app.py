from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
import csv, os, io, uuid
from datetime import datetime
from config import Config
from models import db, User, Material, InventoryLog, CompetitionRecord, ChatMessage
from sqlalchemy import func

app = Flask(__name__)
app.config.from_object(Config)
# 任务二/三：将最大上传限制提高到 500MB，防止大型 ZIP 文件直接导致服务器 500 崩溃
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024
db.init_app(app)

UPLOAD_FOLDER = app.config['UPLOAD_FOLDER']
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

with app.app_context():
    db.create_all()


class CompGroup:
    def __init__(self, name, date):
        self.name = name
        self.date = date
        self.records = []


def get_semester(dt):
    year = dt.year
    month = dt.month
    if 2 <= month <= 7:
        return f"{year - 1}-{year}学年 春季学期"
    elif month == 1:
        return f"{year - 1}-{year}学年 秋季学期"
    else:
        return f"{year}-{year + 1}学年 秋季学期"


def login_required(f):
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            flash('请先登录', 'danger')
            return redirect(url_for('login'))
        user = User.query.get(session['user_id'])
        if not user or user.password_hash != session.get('pwd_hash'):
            session.clear()
            flash('密码已被重置或登录过期，请重新登录。', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)

    wrapper.__name__ = f.__name__
    return wrapper


def admin_required(f):
    def wrapper(*args, **kwargs):
        if not session.get('is_admin'):
            flash('需要管理员权限', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)

    wrapper.__name__ = f.__name__
    return wrapper


@app.route('/')
def index():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        student_id = request.form['student_id']
        if User.query.filter_by(student_id=student_id).first():
            flash('学号已存在', 'danger')
            return redirect(url_for('register'))
        user = User(
            student_id=student_id, name=request.form['name'],
            major=request.form['major'], grade=request.form['grade'],
            class_name=request.form['class_name'], phone=request.form['phone']
        )
        user.set_password(request.form['password'])
        db.session.add(user)
        db.session.commit()
        flash('注册成功！请登录', 'success')
        return redirect(url_for('login'))
    return render_template('register.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        user = User.query.filter_by(student_id=request.form['student_id']).first()
        if user and check_password_hash(user.password_hash, request.form['password']):
            session['user_id'] = user.id
            session['student_id'] = user.student_id
            session['name'] = user.name
            session['is_admin'] = user.is_admin
            session['pwd_hash'] = user.password_hash
            session.permanent = True
            return redirect(url_for('dashboard'))
        flash('学号或密码错误', 'danger')
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/upgrade', methods=['POST'])
@login_required
def upgrade():
    if request.form['invite_code'] == 'yqj13378151525':
        user = User.query.get(session['user_id'])
        user.is_admin = True
        db.session.commit()
        session['is_admin'] = True
        flash('🎉 已成为管理员', 'success')
    else:
        flash('邀请码错误', 'danger')
    return redirect(url_for('profile'))


@app.route('/dashboard')
@login_required
def dashboard():
    total_items = db.session.query(func.sum(Material.stock)).filter(Material.stock > 0).scalar() or 0
    total_types = Material.query.count()
    if session.get('is_admin'):
        total_logs = InventoryLog.query.count()
    else:
        total_logs = InventoryLog.query.filter_by(user_id=session['user_id']).count()
    return render_template('dashboard.html', total_items=total_items, total_types=total_types, total_logs=total_logs)


@app.route('/inventory')
@login_required
def inventory():
    materials = Material.query.all()
    return render_template('inventory.html', materials=materials)


@app.route('/claim/<int:material_id>', methods=['POST'])
@login_required
def claim(material_id):
    material = Material.query.get_or_404(material_id)
    amount = int(request.form['amount'])
    purpose = request.form['purpose']
    action_type = request.form['action_type']

    if material.stock <= 0 or material.stock < amount:
        flash('库存不足或状态未知，无法操作！', 'danger')
        return redirect(url_for('inventory'))

    material.stock -= amount
    status = 'consumed' if action_type == 'consume' else 'pending'

    log = InventoryLog(user_id=session['user_id'], material_id=material_id, amount=amount, purpose=purpose,
                       action_type=action_type, status=status)
    db.session.add(log)
    db.session.commit()

    action_txt = "领用(消耗)" if action_type == 'consume' else "借用"
    flash(f'{action_txt}成功！已扣减 {amount} 件', 'success')
    return redirect(url_for('inventory'))


@app.route('/import_csv', methods=['POST'])
@login_required
@admin_required
def import_csv():
    file = request.files.get('csv_file')
    if not file or file.filename == '':
        return redirect(url_for('inventory'))
    try:
        text = file.read().decode('utf-8-sig') if 'utf-8' else file.read().decode('gbk')
        parsed_rows = list(csv.reader(text.splitlines()))
        header_index, name_idx, category_idx, stock_idx = -1, -1, -1, -1
        for i, row in enumerate(parsed_rows):
            clean = [str(item).replace(' ', '').strip() for item in row]
            if '耗材名称' in clean or '名称' in clean:
                header_index = i
                name_idx = clean.index('耗材名称') if '耗材名称' in clean else clean.index('名称')
                category_idx = clean.index('耗材服务活动名称') if '耗材服务活动名称' in clean else -1
                stock_idx = clean.index('数量') if '数量' in clean else -1
                break
        count = 0
        for i in range(header_index + 1, len(parsed_rows)):
            row = parsed_rows[i]
            if len(row) <= name_idx or not str(row[name_idx]).strip(): continue
            qty_str = str(row[stock_idx]).strip() if stock_idx != -1 and len(row) > stock_idx else '0'
            stock = -1 if qty_str in ['未知', '', '无'] else int(float(qty_str))
            db.session.add(Material(name=str(row[name_idx]).strip(),
                                    category=str(row[category_idx]).strip() if category_idx != -1 else '未分类',
                                    stock=stock))
            count += 1
        db.session.commit()
        flash(f'✅ 成功导入 {count} 条物料！', 'success')
    except Exception as e:
        flash(f'解析出错: {str(e)}', 'danger')
    return redirect(url_for('inventory'))


@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    user = User.query.get(session['user_id'])
    if request.method == 'POST':
        try:
            record = CompetitionRecord(
                user_id=user.id, competition_name=request.form['competition_name'],
                award=request.form['award'], date=datetime.strptime(request.form['date'], '%Y-%m-%d').date(),
                is_team=(request.form.get('is_team') == '1'), teammates=request.form.get('teammates', '')
            )

            if 'certificate' in request.files and request.files['certificate'].filename:
                f = request.files['certificate']
                ext = os.path.splitext(f.filename)
                fname = uuid.uuid4().hex + ext
                f.save(os.path.join(UPLOAD_FOLDER, fname))
                record.certificate_path = f'uploads/{fname}'

            if 'materials' in request.files and request.files['materials'].filename:
                f = request.files['materials']
                # 任务二：强制使用 .zip 后缀保存，彻底避免因为原文件名特殊字符导致的 500 报错
                fname = uuid.uuid4().hex + '.zip'
                f.save(os.path.join(UPLOAD_FOLDER, fname))
                record.materials_path = f'uploads/{fname}'

            db.session.add(record)
            db.session.commit()
            flash('竞赛记录上传成功！系统已自动汇总。', 'success')
        except Exception as e:
            flash(f'上传失败，可能是文件体积过大或格式错误。', 'danger')

        return redirect(url_for('profile'))
    return render_template('profile.html', user=user)


@app.route('/admin/users')
@login_required
@admin_required
def admin_users():
    return render_template('admin_users.html', users=User.query.all())


@app.route('/admin/reset_password/<int:user_id>', methods=['POST'])
@login_required
@admin_required
def reset_password(user_id):
    user = User.query.get_or_404(user_id)
    user.set_password(user.student_id)
    db.session.commit()
    flash(f'已将 {user.name} 的密码重置为其学号。该用户已被强制踢下线。', 'success')
    return redirect(url_for('admin_users'))


@app.route('/logs')
@login_required
def logs():
    all_logs_raw = InventoryLog.query.all()
    semesters = sorted(list(set([get_semester(l.timestamp) for l in all_logs_raw])), reverse=True)

    query = InventoryLog.query.join(User).join(Material)
    if not session.get('is_admin'):
        query = query.filter(InventoryLog.user_id == session['user_id'])

    req_sem = request.args.get('semester', '')
    req_q = request.args.get('q', '').strip()

    if req_q:
        query = query.filter(db.or_(User.name.ilike(f'%{req_q}%'), Material.name.ilike(f'%{req_q}%')))

    filtered_logs = []
    for log in query.order_by(InventoryLog.timestamp.desc()).all():
        log.semester_str = get_semester(log.timestamp)
        if req_sem and log.semester_str != req_sem:
            continue
        filtered_logs.append(log)

    return render_template('logs.html', logs=filtered_logs, semesters=semesters, current_sem=req_sem)


@app.route('/return_ui')
@login_required
def return_ui():
    user_logs = InventoryLog.query.filter_by(user_id=session['user_id']).order_by(InventoryLog.timestamp.desc()).all()
    grouped = {}
    for log in user_logs:
        log.semester_str = get_semester(log.timestamp)
        cat = log.material.category or '未分类耗材'
        if cat not in grouped: grouped[cat] = []
        grouped[cat].append(log)
    return render_template('return.html', grouped_logs=grouped)


@app.route('/process_return', methods=['POST'])
@login_required
def process_return():
    return_ids = request.form.getlist('return_ids')
    count = 0
    for rid in return_ids:
        log = InventoryLog.query.get(rid)
        if log and log.user_id == session['user_id'] and log.status == 'pending':
            log.status = 'returned'
            log.material.stock += log.amount
            count += 1
    db.session.commit()
    flash(f'成功归还 {count} 项物品！', 'success')
    return redirect(url_for('logs'))


@app.route('/competitions')
@login_required
def competitions():
    records = CompetitionRecord.query.order_by(CompetitionRecord.date.desc()).all()
    comps_list, comp_map = [], {}
    for r in records:
        name = r.competition_name
        if name not in comp_map:
            # 任务四：严格指定输出格式为 YYYY/MM/DD
            comp_data = {'name': name, 'date': r.date.strftime('%Y/%m/%d') if r.date else '未知时间', 'records': []}
            comp_map[name] = comp_data
            comps_list.append(comp_data)
        comp_map[name]['records'].append(r)
    return render_template('competitions.html', comps=comps_list)


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)