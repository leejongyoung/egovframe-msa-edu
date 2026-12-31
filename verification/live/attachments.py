"""Use the portal's public attachment API, including the reservation's asynchronous link."""
from base64 import b64decode
import json
import re
import secrets
from urllib.request import Request, urlopen
from uuid import UUID

from probe import GATEWAY, ready
from reservation import fetch

API = '/portal-service/api/v1/'
FILES = [('note.txt', 'text/plain', '예약 증빙\r\n두 번째 줄\n'.encode()),
         ('proof.png', 'image/png', b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='))]


def upload(bearer, files):
    boundary = secrets.token_hex(20)
    parts = []
    for name, media, content in files:
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                      f'Content-Type: {media}\r\n\r\n').encode() + content + b'\r\n')
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="info"\r\n'
                  'Content-Type: application/json\r\n\r\n').encode()
                 + json.dumps({'entityName': 'reserve', 'entityId': '-1'}).encode()
                 + f'\r\n--{boundary}--\r\n'.encode())
    req = Request(GATEWAY + API + 'attachments/upload', data=b''.join(parts), headers={
        'Authorization': 'Bearer ' + bearer, 'Content-Type': 'multipart/form-data; boundary=' + boundary})
    with urlopen(req, timeout=30) as response:
        assert response.status == 201 and response.url == req.full_url
        code = response.read().decode()
        assert re.fullmatch('[a-zA-Z0-9]{20}', code), 'Expected a new attachment group'
        return code


def verify_files(bearer, reservation, code, downloads):
    def linked():
        rows = fetch(API + 'attachments/' + code, bearer=bearer)
        return rows if len(rows) == len(FILES) and all(row['entityId'] == reservation for row in rows) else None

    rows = ready('attachment group linked by the reservation event', linked, 35)
    ids = []
    for index, (row, (name, media, content)) in enumerate(zip(rows, FILES), 1):
        key = str(UUID(row['id']))
        assert row['code'] == code and row['seq'] == index and row['entityName'].endswith('.domain.Reserve')
        assert (row['originalFileName'], row['fileType'], row['size']) == (name, media, len(content))
        assert row['downloadCnt'] == downloads
        req = Request(GATEWAY + API + 'download/' + key, headers={'Authorization': 'Bearer ' + bearer})
        with urlopen(req, timeout=30) as response:
            assert response.status == 200 and response.url == req.full_url
            assert response.headers.get_content_disposition() == 'attachment'
            assert name in response.headers['Content-Disposition'] and response.read() == content
        ids.append(key)
    assert len(set(ids)) == len(FILES)
    assert [row['downloadCnt'] for row in linked()] == [downloads + 1] * len(FILES)
    return ids
