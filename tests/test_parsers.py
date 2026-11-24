import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core.contacts import Contact, ContactBook  # noqa: E402
from memotrace.core.models import MsgType, RawMessage  # noqa: E402
from memotrace.core.parsers import parse_message, parse_xml  # noqa: E402

BOOK = ContactBook({'wxid_f': Contact(username='wxid_f', remark='小F')})


def raw(type_, content='', talker='wxid_f', sender='wxid_f', is_sender=False, compress=None):
    return RawMessage(local_id=1, server_id=11, sort_seq=5, local_type=type_, talker=talker, sender=sender,
                      is_sender=is_sender, create_time=100, status=2, content=content,
                      compress_content=compress)


class ParseXmlTest(unittest.TestCase):
    def test_rejects_doctype_and_entity(self):
        self.assertIsNone(parse_xml("<!DOCTYPE a [<!ENTITY x 'y'>]><a>&x;</a>"))

    def test_malformed_and_empty(self):
        self.assertIsNone(parse_xml('<<'))
        self.assertIsNone(parse_xml(''))
        self.assertIsNone(parse_xml('no tags'))

    def test_skips_prefix_before_first_tag(self):
        self.assertEqual(parse_xml('wxid_x:\n<a>1</a>').text, '1')


class ParseMessageTest(unittest.TestCase):
    def test_text(self):
        m = parse_message(raw(MsgType.TEXT, 'hi'), BOOK)
        self.assertEqual((m.kind, m.text, m.sender_name), ('text', 'hi', '小F'))

    def test_group_prefix_stripped_only_for_received(self):
        m = parse_message(raw(MsgType.TEXT, 'wxid_f:\nhi', talker='1@chatroom'), BOOK)
        self.assertEqual(m.text, 'hi')
        mine = parse_message(raw(MsgType.TEXT, 'wxid_f:\nhi', talker='1@chatroom', is_sender=True), BOOK)
        self.assertEqual(mine.text, 'wxid_f:\nhi')

    def test_system_strips_tags(self):
        m = parse_message(raw(MsgType.SYSTEM, '<sysmsg><revokemsg>撤回了一条消息</revokemsg></sysmsg>'), BOOK)
        self.assertEqual((m.kind, m.text), ('system', '撤回了一条消息'))

    def test_audio_duration(self):
        m = parse_message(raw(MsgType.AUDIO, "<msg><voicemsg voicelength='3200'/></msg>"), BOOK)
        self.assertEqual((m.kind, m.data['duration_ms']), ('audio', 3200))
        bad = parse_message(raw(MsgType.AUDIO, '<<'), BOOK)
        self.assertEqual((bad.kind, bad.data['duration_ms']), ('audio', None))

    def test_position_uses_float_not_eval(self):
        xml = "<msg><location x='31.5' y='121.4' poiname='P' label='L'/></msg>"
        m = parse_message(raw(MsgType.POSITION, xml), BOOK)
        self.assertEqual((m.data['lat'], m.data['lng']), (31.5, 121.4))
        self.assertEqual(m.text, '[位置] P L')
        evil = "<msg><location x='__import__(1)' y='2'/></msg>"
        self.assertIsNone(parse_message(raw(MsgType.POSITION, evil), BOOK).data['lat'])

    def test_xml_only_in_compress_content_still_parses(self):
        xml = "<msg><location x='31.5' y='121.4' poiname='P' label='L'/></msg>"
        m = parse_message(raw(MsgType.POSITION, '', compress=xml.encode('utf-8')), BOOK)
        self.assertEqual((m.data['lat'], m.data['lng'], m.data['poi']), (31.5, 121.4, 'P'))

    def test_link(self):
        xml = '<msg><appmsg><title>标题</title><des>描述</des><url>http://u</url></appmsg></msg>'
        m = parse_message(raw(MsgType.LINK, compress=xml.encode('utf-8')), BOOK)
        self.assertEqual((m.kind, m.text), ('link', '[链接] 标题'))
        self.assertEqual((m.data['desc'], m.data['url']), ('描述', 'http://u'))

    def test_quote(self):
        xml = ('<msg><appmsg><title>回复</title><type>57</type><refermsg><svrid>999</svrid>'
               '<displayname>Bob</displayname><content>原文</content></refermsg></appmsg></msg>')
        m = parse_message(raw(MsgType.QUOTE, compress=xml.encode('utf-8')), BOOK)
        self.assertEqual((m.kind, m.text), ('quote', '回复'))
        self.assertEqual(m.data, {'server_id': 999, 'sender': 'Bob', 'content': '原文'})

    def test_transfer_and_file(self):
        t = '<msg><appmsg><wcpayinfo><feedesc>￥1.00</feedesc></wcpayinfo></appmsg></msg>'
        self.assertEqual(parse_message(raw(MsgType.TRANSFER, t), BOOK).text, '[转账] ￥1.00')
        f = '<msg><appmsg><title>a.pdf</title><appattach><totallen>2048</totallen></appattach></appmsg></msg>'
        m = parse_message(raw(MsgType.FILE, f), BOOK)
        self.assertEqual((m.data['name'], m.data['size']), ('a.pdf', 2048))

    def test_file_md5_and_ext_are_validated(self):
        def f(md5, ext):
            return ('<msg><appmsg><title>a.pdf</title><appattach><totallen>9</totallen><fileext>%s</fileext>'
                    '<md5>%s</md5></appattach></appmsg></msg>' % (ext, md5))
        good = parse_message(raw(MsgType.FILE, f('AB' * 16, 'PDF')), BOOK)
        self.assertEqual((good.data['md5'], good.data['ext']), ('ab' * 16, 'pdf'))
        bad = parse_message(raw(MsgType.FILE, f('../x', '../')), BOOK)
        self.assertNotIn('md5', bad.data)
        self.assertNotIn('ext', bad.data)

    def test_video_md5_and_duration_are_validated(self):
        good = parse_message(raw(MsgType.VIDEO, "<msg><videomsg md5='" + 'AB' * 16 + "' playlength='12'/></msg>"), BOOK)
        self.assertEqual((good.kind, good.data), ('video', {'md5': 'ab' * 16, 'duration_s': 12}))
        for bad in ("<msg><videomsg md5='../x' playlength='x'/></msg>", '<msg/>', ''):
            m = parse_message(raw(MsgType.VIDEO, bad), BOOK)
            self.assertEqual((m.kind, m.data), ('video', {}))

    def test_emoji_only_keeps_valid_md5_and_http_urls(self):
        ok = parse_message(raw(MsgType.EMOJI, "<msg><emoji md5='" + 'CD' * 16 + "' cdnurl='https://cdn.example/e.gif'/></msg>"), BOOK)
        self.assertEqual((ok.kind, ok.data), ('emoji', {'md5': 'cd' * 16, 'url': 'https://cdn.example/e.gif'}))
        bad = parse_message(raw(MsgType.EMOJI, "<msg><emoji md5='zz' cdnurl='javascript:alert(1)'/></msg>"), BOOK)
        self.assertEqual((bad.kind, bad.data), ('emoji', {}))
        self.assertEqual(parse_message(raw(MsgType.EMOJI, ''), BOOK).data, {})

    def test_image_md5_is_validated(self):
        good = parse_message(raw(MsgType.IMAGE, "<msg><img md5='" + 'AB' * 16 + "'/></msg>"), BOOK)
        self.assertEqual((good.kind, good.data), ('image', {'md5': 'ab' * 16}))
        for bad in ("<msg><img md5='../x'/></msg>", "<msg><img md5='abc'/></msg>", '<msg/>', ''):
            self.assertEqual(parse_message(raw(MsgType.IMAGE, bad), BOOK).data, {})

    def test_unknown_type_and_missing_xml_do_not_raise(self):
        m = parse_message(raw(12345, 'x'), BOOK)
        self.assertEqual((m.kind, m.text), ('unknown', '[消息类型 12345]'))
        self.assertEqual(parse_message(raw(MsgType.LINK, ''), BOOK).kind, 'link')

    def test_unknown_sender_has_empty_name(self):
        self.assertEqual(parse_message(raw(MsgType.TEXT, 'x', sender=''), BOOK).sender_name, '')


if __name__ == '__main__':
    unittest.main()
