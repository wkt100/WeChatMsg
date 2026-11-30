import csv
import io
import json
import unittest
from dataclasses import replace

from memotrace.core.exports import export_csv, export_html, export_training_json
from memotrace.core.parsers import ParsedMessage


def message(seq=1, text='你好', *, mine=False, kind='text', time=100):
    return ParsedMessage(local_id=seq, server_id=1000 + seq, sort_seq=seq, create_time=time,
                         talker='friend', sender='friend', sender_name='小艾',
                         is_sender=mine, kind=kind, text=text)


class CsvExportTest(unittest.TestCase):
    def test_streams_with_bom_and_preserves_commas_quotes_and_line_breaks(self):
        def messages():
            yield message(text='第一行,"引号"\n第二行')
            self.fail('导出第一条时不应提前消耗下一条')

        chunks = export_csv(messages())
        header = next(chunks)
        self.assertTrue(header.startswith(chr(0xFEFF)))
        rows = list(csv.DictReader(io.StringIO(header[1:] + next(chunks))))
        self.assertEqual(rows[0]['消息ID'], '1001')
        self.assertEqual(rows[0]['发送人'], '小艾')
        self.assertEqual(rows[0]['内容'], '第一行,"引号"\n第二行')

    def test_neutralizes_spreadsheet_formulas_in_names_and_bodies(self):
        rows = [replace(message(text=' \t=1+1'), sender_name='@SUM(1)'),
                message(2, text='＋1', mine=True)]
        data = ''.join(export_csv(rows)).removeprefix(chr(0xFEFF))
        parsed = list(csv.DictReader(io.StringIO(data)))
        self.assertEqual([(r['发送人'], r['内容']) for r in parsed],
                         [("'@SUM(1)", "' \t=1+1"), ('我', "'＋1")])


class HtmlExportTest(unittest.TestCase):
    def test_content_and_names_are_escaped_without_external_dependencies(self):
        msg = replace(message(text='<script>test</script> & <img src="x">'), sender_name='甲 <乙>')
        page = ''.join(export_html([msg, message(2, '[图片]', kind='image', mine=True)], '<会话>'))
        self.assertIn('<h1>&lt;会话&gt;</h1>', page)
        self.assertIn('甲 &lt;乙&gt;', page)
        self.assertIn('&lt;script&gt;test&lt;/script&gt; &amp;', page)
        self.assertIn('<article class="own">', page)
        self.assertIn('[图片]', page)
        self.assertIn("default-src 'none'", page)
        self.assertNotIn('<script', page)
        self.assertNotIn('<img', page)
        self.assertNotIn('/api/', page)

    def test_empty_archive_is_valid(self):
        page = ''.join(export_html([], '空会话'))
        self.assertIn('所选范围没有消息', page)
        self.assertTrue(page.rstrip().endswith('</html>'))


class TrainingExportTest(unittest.TestCase):
    def test_merges_roles_skips_media_and_requires_completed_exchanges(self):
        rows = [message(1, '不保留开场回复', mine=True), message(2, '问题一'),
                message(3, '补充'), message(4, '[图片]', kind='image'), message(5, '回答一', mine=True),
                message(6, '未回答的问题'), message(7, '问题二', time=221),
                message(8, '回答二', mine=True, time=222)]
        data = json.loads(''.join(export_training_json(rows)))
        self.assertEqual(data, [
            {'conversations': [{'role': 'user', 'content': '问题一\n补充'},
                               {'role': 'assistant', 'content': '回答一'}]},
            {'conversations': [{'role': 'user', 'content': '问题二'},
                               {'role': 'assistant', 'content': '回答二'}]},
        ])

    def test_empty_or_one_sided_history_has_no_examples(self):
        for rows in ([], [message()], [message(mine=True)], [message(kind='audio')]):
            self.assertEqual(json.loads(''.join(export_training_json(rows))), [])

    def test_long_conversation_is_split_into_bounded_examples(self):
        data = json.loads(''.join(export_training_json(
            message(i + 1, mine=i % 2 == 1) for i in range(130))))
        self.assertEqual([len(item['conversations']) for item in data], [64, 64, 2])

    def test_emoji_never_enters_training_data(self):
        rows = [message(1, '[旺柴]'), message(2, '[发怒][偷笑]', mine=True),
                message(3, '[捂脸]我现在都学乖了'), message(4, '好的', mine=True),
                message(5, '[表情]', kind='emoji'), message(6, '[图片]', kind='image', mine=True)]
        data = json.loads(''.join(export_training_json(rows)))
        self.assertEqual(data, [
            {'conversations': [{'role': 'user', 'content': '我现在都学乖了'},
                               {'role': 'assistant', 'content': '好的'}]},
        ])

    def test_plain_brackets_are_not_treated_as_emoji(self):
        rows = [message(1, '[抖音口令]'), message(2, '收到[已收款]', mine=True)]
        data = json.loads(''.join(export_training_json(rows)))
        self.assertEqual(data, [
            {'conversations': [{'role': 'user', 'content': '[抖音口令]'},
                               {'role': 'assistant', 'content': '收到[已收款]'}]},
        ])
