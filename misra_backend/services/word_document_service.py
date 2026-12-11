"""Validate Word packages and render their pages locally for review."""
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


DOCUMENT_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'
_UNSAFE_FIELD = re.compile(r'\b(?:DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE|LINK|DATABASE)\b', re.I)


def _validate_package(path):
    with ZipFile(path) as archive:
        entries = archive.infolist()
        names = {entry.filename.lower() for entry in entries}
        if (len(entries) > 2000 or len(names) != len(entries)
                or sum(entry.file_size for entry in entries) > 128 * 1024 * 1024):
            raise ValueError('Word document exceeds its package limits.')
        if not {'[content_types].xml', 'word/document.xml', '_rels/.rels'} <= names:
            raise ValueError('File is missing required Word document parts.')
        for entry in entries:
            name = entry.filename.lower()
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith('/') or '\\' in name or ':' in name or '..' in parts
                    or entry.flag_bits & 1
                    or any(part in {'embeddings', 'activex', 'customui'} for part in parts)
                    or 'vbaproject' in name):
                raise ValueError('Word documents with embedded objects, macros or unsafe parts are unsupported.')
            if not name.endswith(('.xml', '.rels')):
                continue
            if entry.file_size > 8 * 1024 * 1024:
                raise ValueError('A Word document XML part exceeds its limit.')
            data = archive.read(entry)
            if re.search(rb'<!\s*(?:DOCTYPE|ENTITY)', data.replace(b'\x00', b''), re.I):
                raise ValueError('Word XML declarations must not contain external entities.')
            root = ElementTree.fromstring(data)
            if name == '[content_types].xml' and not any(
                node.get('PartName') == '/word/document.xml' and node.get('ContentType') == DOCUMENT_TYPE
                for node in root
            ):
                raise ValueError('Choose a standard DOCX document.')
            if name.endswith('.rels') and any(
                node.get('TargetMode', '').casefold() == 'external'
                and not (node.get('Type', '').endswith('/hyperlink')
                         and node.get('Target', '').lower().startswith(('http://', 'https://')))
                for node in root
            ):
                raise ValueError('Word documents with external content are unsupported.')
            if name.startswith('word/') and name.endswith('.xml'):
                fields = [node.text or '' for node in root.iter() if node.tag.endswith('}instrText')]
                fields.extend(value for node in root.iter() for key, value in node.attrib.items()
                              if key.endswith('}instr'))
                if _UNSAFE_FIELD.search(''.join(fields)) or any(_UNSAFE_FIELD.search(field) for field in fields):
                    raise ValueError('Word document fields must not import external content.')


def convert_word_document(source, destination):
    from services.upload_security_service import UploadValidationError

    try:
        _validate_package(source)
    except (OSError, ValueError, ElementTree.ParseError, BadZipFile, RuntimeError, NotImplementedError) as error:
        raise UploadValidationError(422, 'The DOCX is invalid or contains unsupported active or linked content.') from error

    converter = os.getenv('DOCX_CONVERTER') or shutil.which('soffice')
    if not converter and os.name == 'nt':
        installed = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'LibreOffice/program/soffice.com'
        if installed.is_file():
            converter = str(installed)
    if not converter:
        raise UploadValidationError(422, 'Word conversion is unavailable. Upload a PDF or configure LibreOffice.')
    try:
        subprocess.run([
            converter, f'-env:UserInstallation={(destination.parent / "profile").as_uri()}',
            '--headless', '--norestore', '--convert-to', 'pdf:writer_pdf_Export',
            '--outdir', str(destination.parent), str(source),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except (OSError, subprocess.SubprocessError) as error:
        raise UploadValidationError(422, 'Could not render the Word document. Save it as a PDF and try again.') from error
    if not destination.is_file() or not destination.stat().st_size:
        raise UploadValidationError(422, 'The Word document did not render to PDF.')
