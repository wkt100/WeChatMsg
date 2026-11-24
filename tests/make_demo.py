'''生成演示用的合成 V4 数据库：python tests/make_demo.py <输出目录>。不涉及任何真实聊天数据。'''
import hashlib
import sqlite3
import sys
from pathlib import Path

root = Path(sys.argv[1])
for s in ('message', 'contact', 'session'):
    (root / s).mkdir(parents=True, exist_ok=True)

A, B, G, ME = 'wxid_a', 'wxid_b', '9@chatroom', 'wxid_me'
ids = {ME: 1, A: 2, B: 3}


def tb(u):
    return 'Msg_' + hashlib.md5(u.encode()).hexdigest()


m = sqlite3.connect(root / 'message' / 'message_0.db')
m.execute('CREATE TABLE Name2Id (user_name TEXT)')
m.executemany('INSERT INTO Name2Id VALUES (?)', [(k,) for k in ids])
for u in (A, G):
    m.execute('CREATE TABLE ' + tb(u) + ' (local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, upload_status INTEGER, server_seq INTEGER, origin_source INTEGER, source BLOB, message_content BLOB, compress_content BLOB, packed_info_data BLOB)')


def add(u, seq, typ, who, text='', xml=None):
    if u.endswith('@chatroom') and who != ME and typ == 1:
        text = who + ':\n' + text
    m.execute('INSERT INTO ' + tb(u) + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, upload_status, server_seq, origin_source, message_content, compress_content) VALUES (?,?,?,?,?,0,0,0,0,?,?)', (9000 + seq, typ, seq, ids[who], 1700000000 + seq * 700, text, xml.encode() if xml else None))


def app(inner):
    return '<msg><appmsg>' + inner + '</appmsg></msg>'


add(A, 1, 1, A, '在吗？看看这个')
add(A, 2, 1, ME, '在的，发来看看')
add(A, 3, 21474836529, A, xml=app('<title>留痕：我的数据我做主</title><des>本地解密、解析、浏览聊天记录</des><url>https://memotrace.cn/</url>'))
FILE_MD5 = 'e' * 32
(root / 'media' / 'files').mkdir(parents=True, exist_ok=True)
(root / 'media' / 'files' / (FILE_MD5 + '.pdf')).write_bytes(b'%PDF-1.4\n% demo file\n')
add(A, 4, 25769803825, A, xml=app('<title>会议纪要.pdf</title><appattach><totallen>2411724</totallen><fileext>pdf</fileext><md5>' + FILE_MD5 + '</md5></appattach>'))
add(A, 5, 8589934592049, ME, xml=app('<wcpayinfo><feedesc>￥88.00</feedesc></wcpayinfo>'))
add(A, 6, 48, A, xml='<msg><location x=`31.2304` y=`121.4737` poiname=`外滩` label=`上海市黄浦区中山东一路`/></msg>'.replace('`', chr(39)))
add(A, 7, 244813135921, ME, xml=app('<title>好的，我周五到</title><type>57</type><refermsg><svrid>9004</svrid><displayname>小艾</displayname><content>会议纪要.pdf</content></refermsg>'))
add(A, 8, 10000, A, '<sysmsg><revokemsg>小艾撤回了一条消息</revokemsg></sysmsg>')
import struct
import zlib


def make_png(w=160, h=100):
    rows = b''.join(b'\x00' + b''.join(bytes((x * 255 // w, y * 255 // h, 160)) for x in range(w)) for y in range(h))

    def chunk(tag, data):
        body = tag + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')


IMG_MD5 = 'd' * 32
(root / 'media').mkdir(exist_ok=True)
(root / 'media' / (IMG_MD5 + '.png')).write_bytes(make_png())
add(A, 9, 3, A, '<msg><img md5="' + IMG_MD5 + '"/></msg>')
add(A, 10, 1, A, '<script>alert(1)</script> 这条用来检查转义')
for i in range(11, 131):
    add(A, i, 1, A if i % 2 else ME, '第 %d 条测试消息' % i)

add(G, 1, 1, A, '大家好')
add(G, 2, 1, B, '欢迎欢迎')
add(G, 3, 1, ME, '周末聚餐的地方定了吗？')
add(G, 4, 21474836529, B, xml=app('<title>餐厅推荐</title><des>人均 80，离地铁近</des><url>javascript:alert(1)</url>'))
add(G, 5, 244813135921, A, xml=app('<title>这家可以</title><type>57</type><refermsg><svrid>9003</svrid><displayname>我</displayname><content>周末聚餐的地方定了吗？</content></refermsg>'))
add(A, 131, 34, A, '<msg><voicemsg voicelength="3200"/></msg>')
add(A, 132, 34, ME, '<msg><voicemsg voicelength="1500"/></msg>')
media_db = sqlite3.connect(root / 'message' / 'media_0.db')
media_db.execute('CREATE TABLE VoiceInfo (svr_id INTEGER, voice_data BLOB)')
media_db.execute('INSERT INTO VoiceInfo VALUES (?, ?)', (9000 + 131, b'#!SILK_V3' + b'\x00' * 32))  # 132 号故意没有语音数据
media_db.commit()
media_db.close()
BIG = 'wxid_big'
ids[BIG] = 4
m.execute('INSERT INTO Name2Id VALUES (?)', (BIG,))
m.execute('CREATE TABLE ' + tb(BIG) + ' (local_id INTEGER PRIMARY KEY AUTOINCREMENT, server_id INTEGER, local_type INTEGER, sort_seq INTEGER, real_sender_id INTEGER, create_time INTEGER, status INTEGER, upload_status INTEGER, server_seq INTEGER, origin_source INTEGER, source BLOB, message_content BLOB, compress_content BLOB, packed_info_data BLOB)')
for i in range(1, 1001):
    m.execute('INSERT INTO ' + tb(BIG) + ' (server_id, local_type, sort_seq, real_sender_id, create_time, status, upload_status, server_seq, origin_source, message_content) VALUES (?,1,?,?,?,0,0,0,0,?)', (20000 + i, i, ids[BIG] if i % 2 else ids[ME], 1700000000 + i * 3000, '长会话第 %d 条' % i))
m.commit()
m.close()

c = sqlite3.connect(root / 'contact' / 'contact.db')
c.execute('CREATE TABLE contact (username TEXT, alias TEXT, local_type INTEGER, remark TEXT, nick_name TEXT, small_head_url TEXT, big_head_url TEXT)')
c.executemany('INSERT INTO contact VALUES (?,?,?,?,?,?,?)', [
    (A, 'alice01', 1, '小艾', 'Alice', None, None),
    (B, '', 1, '', '老王', None, None),
    (G, '', 2, '', '周末饭搭子', None, None),
    (ME, '', 1, '', '我', None, None),
])
c.commit()
c.close()

s = sqlite3.connect(root / 'session' / 'session.db')
s.execute('CREATE TABLE SessionTable (username TEXT, unread_count INTEGER, summary TEXT, last_timestamp INTEGER, sort_timestamp INTEGER)')
s.executemany('INSERT INTO SessionTable VALUES (?,?,?,?,?)', [
    (A, 2, '第 130 条测试消息', 1700091000, 300),
    (G, 1, '这家可以', 1700003500, 200),
    ('wxid_big', 0, '长会话第 1000 条', 1703000000, 100),
])
s.commit()
s.close()
print(root)
