import asyncio, json, os, sqlite3, urllib.request
from datetime import datetime, timezone
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
BASE=Path(__file__).resolve().parent
load_dotenv(BASE/'.env')
TOKEN=os.getenv('DISCORD_TOKEN','')
RATE=float(os.getenv('USD_RUB_RATE','90'))
RATE_UPDATED='резервный курс из .env'
RATE_FILE=BASE/'exchange_rate.json'
MONEY_CHANNEL_ID=1571204953589031114
DB=BASE/'bot.sqlite3'
def load_saved_rate():
 global RATE,RATE_UPDATED
 try:
  data=json.loads(RATE_FILE.read_text(encoding='utf-8')); value=float(data['rate'])
  if value>0: RATE=value; RATE_UPDATED=data.get('updated','локальный кэш')
 except (OSError,ValueError,KeyError,json.JSONDecodeError): pass
def fetch_rate():
 request=urllib.request.Request('https://open.er-api.com/v6/latest/USD',headers={'User-Agent':'w7m-team-discord-bot/1.0'})
 with urllib.request.urlopen(request,timeout=10) as response: data=json.loads(response.read().decode('utf-8'))
 value=float(data['rates']['RUB'])
 if value<=0: raise ValueError('API returned invalid USD/RUB rate')
 return value
def conn():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
async def rate_updater():
 global RATE,RATE_UPDATED
 await bot.wait_until_ready()
 while not bot.is_closed():
  try:
   value=await asyncio.to_thread(fetch_rate); updated=datetime.now(timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
   RATE=value; RATE_UPDATED=updated
   RATE_FILE.write_text(json.dumps({'rate':RATE,'updated':updated},ensure_ascii=False,indent=2),encoding='utf-8')
   print(f'USD/RUB обновлён: {RATE:.4f} ({updated})')
  except Exception as exc: print(f'Не удалось обновить курс; остаётся {RATE:.4f}: {exc}')
  await asyncio.sleep(3600)
def init_db():
 with conn() as c:
  c.executescript('''CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY,guild_id INTEGER,channel_id INTEGER,message_id INTEGER,buyer TEXT,rubles REAL,task TEXT,server TEXT,slots INTEGER,creator_id INTEGER,status TEXT DEFAULT 'open',created_at TEXT); CREATE TABLE IF NOT EXISTS workers(order_id INTEGER,user_id INTEGER,points INTEGER,PRIMARY KEY(order_id,user_id)); CREATE TABLE IF NOT EXISTS payouts(id INTEGER PRIMARY KEY,user_id INTEGER,rubles REAL,note TEXT,created_at TEXT); CREATE TABLE IF NOT EXISTS steam_accounts(id INTEGER PRIMARY KEY,login TEXT UNIQUE,password TEXT,note TEXT,issued_to INTEGER,issued_at TEXT);''')
def money(r): return f"{r:,.2f} ₽ / ${r/RATE:,.2f}".replace(',',' ')
def footer(e):
 e.set_footer(text='w7m Team — '+datetime.now().astimezone().strftime('%d.%m.%y %H:%M:%S'),icon_url='attachment://pfp.png' if (BASE/'pfp.png').exists() else None)
def file(): return discord.File(BASE/'pfp.png',filename='pfp.png') if (BASE/'pfp.png').exists() else None
def embed_order(row,workers):
 e=discord.Embed(title=f"Заказ #{row['id']}",color=discord.Color.blurple())
 for name,value,inline in [('Покупатель',row['buyer'],True),('Сумма',money(row['rubles']),True),('Сервер',row['server'],True),('Задание',row['task'],False)]: e.add_field(name=name,value=value,inline=inline)
 e.add_field(name=f"Работники ({len(workers)}/{row['slots']})",value='\n'.join(f"<@{w['user_id']}>"+(f" — {w['points']} б." if w['points'] else '') for w in workers) or 'Пока нет',inline=False)
 e.add_field(name='Статус',value={'open':'Открыт','confirmed':'Подтверждён','cancelled':'Отменён'}.get(row['status'],row['status']))
 footer(e); return e
async def refresh_order(bot,oid):
 with conn() as c:
  row=c.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone(); workers=c.execute('SELECT * FROM workers WHERE order_id=? ORDER BY user_id',(oid,)).fetchall()
 if row and row['message_id']:
  ch=bot.get_channel(row['channel_id'])
  if ch:
   try:
    m=await ch.fetch_message(row['message_id']); f=file(); await m.edit(embed=embed_order(row,workers),view=OrderView(bot,oid,row['status']),attachments=[f] if f else [])
   except (discord.NotFound,discord.Forbidden): pass
class OrderModal(discord.ui.Modal,title='Новый заказ'):
 buyer=discord.ui.TextInput(label='Кто купил',max_length=100)
 rubles=discord.ui.TextInput(label='Сумма в рублях',placeholder='Например: 1500',max_length=20)
 task=discord.ui.TextInput(label='Что нужно сделать',style=discord.TextStyle.paragraph,max_length=1000)
 server=discord.ui.TextInput(label='Сервер',max_length=100)
 slots=discord.ui.TextInput(label='Сколько работников (1–5)',placeholder='1',max_length=1)
 def __init__(self,bot): super().__init__(); self.bot=bot
 async def on_submit(self,i):
  try:
   amount=float(self.rubles.value.replace(',','.')); slots=int(self.slots.value)
   if amount<=0 or not 1<=slots<=5: raise ValueError
  except ValueError: return await i.response.send_message('Сумма должна быть больше нуля, работников — от 1 до 5.',ephemeral=True)
  with conn() as c:
   cur=c.execute('INSERT INTO orders(guild_id,channel_id,buyer,rubles,task,server,slots,creator_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(i.guild_id,i.channel_id,self.buyer.value,amount,self.task.value,self.server.value,slots,i.user.id,datetime.now(timezone.utc).isoformat())); oid=cur.lastrowid
   c.execute('INSERT INTO workers(order_id,user_id) VALUES(?,?)',(oid,i.user.id)); row=c.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
  await i.response.send_message(embed=embed_order(row,[{'user_id':i.user.id,'points':None}]),view=OrderView(self.bot,oid),file=file())
  m=await i.original_response()
  with conn() as c: c.execute('UPDATE orders SET message_id=? WHERE id=?',(m.id,oid))
class PointsModal(discord.ui.Modal,title='Баллы работников'):
 def __init__(self,bot,oid,ids):
  super().__init__(); self.bot,self.oid,self.ids=bot,oid,ids
  for n,uid in enumerate(ids): self.add_item(discord.ui.TextInput(label=f'Баллы работника {n+1}',placeholder='1, 2 или 3',max_length=1))
 async def on_submit(self,i):
  try:
   pts=[int(x.value) for x in self.children]
   if any(x not in (1,2,3) for x in pts): raise ValueError
  except ValueError: return await i.response.send_message('Для каждого работника укажите 1, 2 или 3.',ephemeral=True)
  with conn() as c: c.executemany('UPDATE workers SET points=? WHERE order_id=? AND user_id=?',[(p,self.oid,u) for p,u in zip(pts,self.ids)])
  await i.response.send_message('Баллы сохранены.',ephemeral=True); await refresh_order(self.bot,self.oid)

class OrderView(discord.ui.View):
 def __init__(self,bot,oid,status='open'):
  super().__init__(timeout=None); self.bot,self.oid,self.status=bot,oid,status
  with conn() as c:
   row=c.execute('SELECT slots FROM orders WHERE id=?',(oid,)).fetchone(); workers=c.execute('SELECT user_id,points FROM workers WHERE order_id=?',(oid,)).fetchall()
  self.join.disabled=status!='open' or not row or len(workers)>=row['slots']; self.cancel.disabled=self.confirm.disabled=status!='open'; self.points.disabled=status!='open' or len(workers)<2
 @discord.ui.button(label='＋ Записаться',style=discord.ButtonStyle.success,custom_id='funpay:join')
 async def join(self,i,b):
  with conn() as c:
   row=c.execute('SELECT * FROM orders WHERE id=?',(self.oid,)).fetchone(); n=c.execute('SELECT COUNT(*) FROM workers WHERE order_id=?',(self.oid,)).fetchone()[0]; exists=c.execute('SELECT 1 FROM workers WHERE order_id=? AND user_id=?',(self.oid,i.user.id)).fetchone()
   if not row or row['status']!='open': return await i.response.send_message('Заказ закрыт.',ephemeral=True)
   if exists or n>=row['slots']: return await i.response.send_message('Вы записаны или свободных мест нет.',ephemeral=True)
   c.execute('INSERT INTO workers(order_id,user_id) VALUES(?,?)',(self.oid,i.user.id))
  await i.response.send_message('Вы записаны.',ephemeral=True); await refresh_order(self.bot,self.oid)
 @discord.ui.button(label='Выбрать процент',style=discord.ButtonStyle.primary,custom_id='funpay:points')
 async def points(self,i,b):
  with conn() as c: ids=[r[0] for r in c.execute('SELECT user_id FROM workers WHERE order_id=? ORDER BY user_id',(self.oid,)).fetchall()]
  if len(ids)<2: return await i.response.send_message('Для одного работника распределение не требуется.',ephemeral=True)
  if i.user.id not in ids and not i.user.guild_permissions.manage_guild: return await i.response.send_message('Нет прав на распределение.',ephemeral=True)
  await i.response.send_modal(PointsModal(self.bot,self.oid,ids))
 async def close_order(self,i,status):
  with conn() as c:
   row=c.execute('SELECT * FROM orders WHERE id=?',(self.oid,)).fetchone()
   if not row or row['status']!='open': return await i.response.send_message('Заказ уже закрыт.',ephemeral=True)
   if i.user.id!=row['creator_id'] and not i.user.guild_permissions.manage_guild: return await i.response.send_message('Закрыть может автор или модератор.',ephemeral=True)
   workers=c.execute('SELECT points FROM workers WHERE order_id=?',(self.oid,)).fetchall()
   if status=='confirmed' and len(workers)>1 and any(w[0] not in (1,2,3) for w in workers): return await i.response.send_message('Сначала распределите баллы.',ephemeral=True)
   c.execute('UPDATE orders SET status=? WHERE id=?',(status,self.oid))
  await i.response.send_message('Заказ подтверждён.' if status=='confirmed' else 'Заказ отменён.',ephemeral=True); await refresh_order(self.bot,self.oid)
 @discord.ui.button(label='Отменить',style=discord.ButtonStyle.danger,custom_id='funpay:cancel')
 async def cancel(self,i,b): await self.close_order(i,'cancelled')
 @discord.ui.button(label='Подтвердить',style=discord.ButtonStyle.success,custom_id='funpay:confirm')
 async def confirm(self,i,b): await self.close_order(i,'confirmed')

class FinanceModal(discord.ui.Modal,title='Вывод средств'):
 person=discord.ui.TextInput(label='Получатель (упоминание или ID)',max_length=100)
 rubles=discord.ui.TextInput(label='Сумма в рублях',max_length=20)
 note=discord.ui.TextInput(label='Комментарий',required=False,max_length=300)
 async def on_submit(self,i):
  try:
   uid=int(''.join(ch for ch in self.person.value if ch.isdigit())); amount=float(self.rubles.value.replace(',','.')); member=i.guild.get_member(uid)
   if amount<=0 or not member: raise ValueError
  except ValueError: return await i.response.send_message('Укажите участника сервера и корректную сумму.',ephemeral=True)
  with conn() as c: c.execute('INSERT INTO payouts(user_id,rubles,note,created_at) VALUES(?,?,?,?)',(uid,amount,self.note.value or '—',datetime.now(timezone.utc).isoformat()))
  e=discord.Embed(title='💸 Вывод средств',color=discord.Color.green()); e.add_field(name='Получатель',value=member.mention,inline=True); e.add_field(name='Сумма',value=money(amount),inline=True); e.add_field(name='Комментарий',value=self.note.value or '—'); e.add_field(name='Оформил',value=i.user.mention); footer(e)
  await i.response.send_message(embed=e,file=file())
class FinanceView(discord.ui.View):
 @discord.ui.button(label='Оформить вывод',style=discord.ButtonStyle.success,custom_id='funpay:finance')
 async def finance(self,i,b):
  if not i.user.guild_permissions.manage_guild: return await i.response.send_message('Доступно администраторам сервера.',ephemeral=True)
  await i.response.send_modal(FinanceModal())

# ---------- STEAM ----------
def parse_accounts(text):
 out=[]
 for line in text.splitlines():
  line=line.strip()
  if not line: continue
  for sep in (':',';','\t',' '):
   if sep in line:
    login,password=line.split(sep,1); login,password=login.strip(),password.strip()
    if login and password: out.append((login,password))
    break
 return out
def embed_account(login,password,note=None):
 e=discord.Embed(title='🔐 Доступ к Steam',color=discord.Color.blue())
 e.add_field(name='Логин',value=f'`{login}`',inline=True)
 e.add_field(name='Пароль',value=f'`{password}`',inline=True)
 if note: e.add_field(name='Пометка',value=note,inline=False)
 footer(e); return e
class SteamAddModal(discord.ui.Modal,title='Добавить аккаунты Steam'):
 data=discord.ui.TextInput(label='Аккаунты',style=discord.TextStyle.paragraph,placeholder='login:password — по одному в строке',max_length=4000)
 note=discord.ui.TextInput(label='Общая пометка',required=False,max_length=100)
 async def on_submit(self,i):
  pairs=parse_accounts(self.data.value)
  if not pairs: return await i.response.send_message('Не нашёл ни одной пары login:password.',ephemeral=True)
  added=0
  with conn() as c:
   for login,password in pairs:
    cur=c.execute('INSERT OR IGNORE INTO steam_accounts(login,password,note) VALUES(?,?,?)',(login,password,self.note.value or None)); added+=cur.rowcount
  await i.response.send_message(f'Добавлено: {added}. Пропущено дублей: {len(pairs)-added}.',ephemeral=True)

bot=commands.Bot(command_prefix='!',intents=discord.Intents.default())
@bot.event
async def on_ready():
 init_db(); bot.add_view(FinanceView())
 load_saved_rate()
 if not getattr(bot,'rate_task',None) or bot.rate_task.done(): bot.rate_task=asyncio.create_task(rate_updater())
 with conn() as c: rows=c.execute("SELECT id,status FROM orders WHERE status='open'").fetchall()
 for r in rows: bot.add_view(OrderView(bot,r['id'],r['status']))
 ch=bot.get_channel(MONEY_CHANNEL_ID)
 if ch:
  p=BASE/'money_cut.txt'; text=p.read_text(encoding='utf-8').strip() if p.exists() else '# MONEY CUT'; found=False
  async for m in ch.history(limit=100):
   if m.author==bot.user and any(e.description and e.description.strip()==text for e in m.embeds): found=True; break
  if not found:
   e=discord.Embed(description=text,color=discord.Color.gold()); footer(e); await ch.send(embed=e,file=file())
  print(f'Бот запущен: {bot.user}')

@bot.tree.command(name='order',description='Создать заказ FunPay')
async def order(i:discord.Interaction): await i.response.send_modal(OrderModal(bot))
@bot.tree.command(name='finance',description='Оформить вывод средств работнику')
async def finance(i:discord.Interaction):
 if not i.user.guild_permissions.manage_guild: return await i.response.send_message('Доступно администраторам сервера.',ephemeral=True)
 await i.response.send_modal(FinanceModal())
@bot.tree.command(name='profile',description='Посмотреть профиль работника')
@app_commands.describe(worker='Участник сервера (по умолчанию вы)')
async def profile(i:discord.Interaction,worker:discord.Member=None):
 m=worker or i.user
 with conn() as c:
  orders=c.execute("SELECT COUNT(DISTINCT o.id) FROM orders o JOIN workers w ON o.id=w.order_id WHERE w.user_id=? AND o.status='confirmed'",(m.id,)).fetchone()[0]
  p=c.execute('SELECT COALESCE(SUM(rubles),0),COUNT(*) FROM payouts WHERE user_id=?',(m.id,)).fetchone()
  avg=c.execute("SELECT AVG(w.points) FROM workers w JOIN orders o ON o.id=w.order_id WHERE w.user_id=? AND o.status='confirmed' AND w.points IS NOT NULL",(m.id,)).fetchone()[0]
  opened=c.execute("SELECT COUNT(*) FROM workers w JOIN orders o ON o.id=w.order_id WHERE w.user_id=? AND o.status='open'",(m.id,)).fetchone()[0]
 e=discord.Embed(title=f'Профиль — {m.display_name}',color=discord.Color.blurple()); e.set_thumbnail(url=m.display_avatar.url)
 for n,v in [('Подтверждённых заказов',orders),('Выводов',p[1]),('Всего выведено',money(p[0])),('Средний балл',f'{avg:.2f} / 3' if avg is not None else 'Нет данных'),('Открытых заказов',opened)]: e.add_field(name=n,value=str(v),inline=True)
 footer(e); await i.response.send_message(embed=e,file=file())
@bot.tree.command(name='rate',description='Показать текущий курс USD/RUB')
async def rate(i:discord.Interaction):
 e=discord.Embed(title='Текущий курс',description=f'1 USD = {RATE:.4f} RUB',color=discord.Color.gold()); e.add_field(name='Обновлён',value=RATE_UPDATED); footer(e)
 await i.response.send_message(embed=e,ephemeral=True)
@bot.tree.command(name='steam',description='Получить логин и пароль от Steam')
async def steam(i:discord.Interaction):
 if i.channel_id!=MONEY_CHANNEL_ID: return await i.response.send_message(f'Команда работает только в <#{MONEY_CHANNEL_ID}>.',ephemeral=True)
 with conn() as c:
  row=c.execute('SELECT * FROM steam_accounts WHERE issued_to=? ORDER BY issued_at LIMIT 1',(i.user.id,)).fetchone()
  if not row:
   row=c.execute('SELECT * FROM steam_accounts WHERE issued_to IS NULL ORDER BY id LIMIT 1').fetchone()
   if not row: return await i.response.send_message('Свободных аккаунтов нет — обратитесь к администратору.',ephemeral=True)
   c.execute('UPDATE steam_accounts SET issued_to=?,issued_at=? WHERE id=?',(i.user.id,datetime.now(timezone.utc).isoformat(),row['id']))
 await i.response.send_message(embed=embed_account(row['login'],row['password'],row['note']),ephemeral=True,file=file())
@bot.tree.command(name='steam_add',description='Добавить аккаунты Steam (только администраторы)')
@app_commands.default_permissions(administrator=True)
async def steam_add(i:discord.Interaction):
 if not i.user.guild_permissions.manage_guild: return await i.response.send_message('Только администраторам.',ephemeral=True)
 await i.response.send_modal(SteamAddModal())
@bot.tree.command(name='steam_release',description='Вернуть аккаунт участника в пул')
@app_commands.describe(member='Участник, чей аккаунт освободить')
@app_commands.default_permissions(administrator=True)
async def steam_release(i:discord.Interaction,member:discord.Member):
 if not i.user.guild_permissions.manage_guild: return await i.response.send_message('Только администраторам.',ephemeral=True)
 with conn() as c:
  cur=c.execute('UPDATE steam_accounts SET issued_to=NULL,issued_at=NULL WHERE issued_to=?',(member.id,))
 await i.response.send_message(f'Освобождено аккаунтов: {cur.rowcount}.' if cur.rowcount else 'У участника нет выданных аккаунтов.',ephemeral=True)
@bot.tree.command(name='steam_stats',description='Статистика пула аккаунтов Steam')
@app_commands.default_permissions(administrator=True)
async def steam_stats(i:discord.Interaction):
 if not i.user.guild_permissions.manage_guild: return await i.response.send_message('Только администраторам.',ephemeral=True)
 with conn() as c:
  total=c.execute('SELECT COUNT(*) FROM steam_accounts').fetchone()[0]; free=c.execute('SELECT COUNT(*) FROM steam_accounts WHERE issued_to IS NULL').fetchone()[0]
  holders=c.execute('SELECT issued_to,COUNT(*) FROM steam_accounts WHERE issued_to IS NOT NULL GROUP BY issued_to ORDER BY 2 DESC LIMIT 10').fetchall()
 e=discord.Embed(title='Пул аккаунтов Steam',color=discord.Color.blue()); e.add_field(name='Всего',value=total,inline=True); e.add_field(name='Свободно',value=free,inline=True); e.add_field(name='Выдано',value=total-free,inline=True)
 e.add_field(name='Кому выдано (топ 10)',value='\n'.join(f'<@{r[0]}> — {r[1]}' for r in holders) or 'Никому',inline=False); footer(e)
 await i.response.send_message(embed=e,ephemeral=True,file=file())
@bot.tree.command(name='sync',description='Синхронизировать слэш-команды')
@app_commands.default_permissions(administrator=True)
async def sync(i:discord.Interaction):
 if not i.user.guild_permissions.manage_guild: return await i.response.send_message('Только администраторам.',ephemeral=True)
 await bot.tree.sync()
 await i.response.send_message('Слэш-команды синхронизированы.',ephemeral=True)

async def main():
 if not TOKEN: raise RuntimeError('Укажите DISCORD_TOKEN в .env (см. .env.example).')
 init_db()
 async with bot: await bot.start(TOKEN)

if __name__=='__main__': asyncio.run(main())