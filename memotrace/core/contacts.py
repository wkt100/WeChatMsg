'''联系人预载入：一次性读入内存字典，解析阶段只查字典，不再逐条查库。'''
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from .db import open_readonly


@dataclass(frozen=True, slots=True)
class Contact:
    username: str
    alias: str = ''
    remark: str = ''
    nick_name: str = ''
    avatar_url: str = ''
    local_type: int = 0

    @property
    def display_name(self) -> str:
        '''备注优先，其次昵称，再次微信号，最后退回 wxid。'''
        return self.remark or self.nick_name or self.alias or self.username


class ContactBook:
    def __init__(self, contacts: Dict[str, Contact]):
        self._contacts = contacts

    def __len__(self) -> int:
        return len(self._contacts)

    def __contains__(self, username: str) -> bool:
        return username in self._contacts

    def get(self, username: str) -> Contact:
        '''未收录的联系人（例如已退群的成员）返回只含 wxid 的占位对象。'''
        return self._contacts.get(username) or Contact(username=username)

    def display_name(self, username: str) -> str:
        return self.get(username).display_name


def load_contacts(db_path) -> ContactBook:
    '''只读载入 contact 表的全部联系人。'''
    sql = ('SELECT username, alias, local_type, remark, nick_name, small_head_url, big_head_url '
           'FROM contact')
    conn = open_readonly(db_path)
    try:
        contacts = {}
        for row in conn.execute(sql):
            username = row['username']
            if not username:
                continue
            contacts[username] = Contact(
                username=username,
                alias=row['alias'] or '',
                remark=row['remark'] or '',
                nick_name=row['nick_name'] or '',
                avatar_url=row['small_head_url'] or row['big_head_url'] or '',
                local_type=row['local_type'] or 0,
            )
        return ContactBook(contacts)
    finally:
        conn.close()
