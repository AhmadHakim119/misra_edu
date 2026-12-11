"""Build a fixed mark sheet followed by the original submitted pages."""

from io import BytesIO
from unicodedata import decimal

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject

from services.answer_location_service import stored_path
from services.upload_security_service import upload_limits


_PAPER_MARKUP = {'/Text', '/FreeText', '/Line', '/Square', '/Circle', '/Polygon', '/PolyLine',
                 '/Highlight', '/Underline', '/Squiggly', '/StrikeOut', '/Stamp', '/Caret', '/Ink'}


def _keep_printable_markup(reader):
    for page in reader.pages:
        if '/Annots' not in page:
            continue
        visible = ArrayObject()
        for ref in page['/Annots']:
            annotation = ref.get_object()
            if annotation.get('/Subtype') not in _PAPER_MARKUP:
                continue
            for key in ('/A', '/AA', '/Popup', '/Parent', '/IRT'):
                annotation.pop(key, None)
            visible.append(ref)
        page[NameObject('/Annots')] = visible


def _label(value, fallback):
    if value is None:
        return fallback
    value = ''.join(str(decimal(char)) if char.isdecimal() else char for char in str(value))
    return value if value.isascii() and value.isprintable() else fallback


def _write_mark_sheet(writer, heading, trace, lines):
    for start in range(0, len(lines), 35):
        page = writer.add_blank_page(width=595, height=842)
        name = NameObject
        page[name('/Resources')] = DictionaryObject({name('/Font'): DictionaryObject({
            name(key): DictionaryObject({name('/Type'): name('/Font'), name('/Subtype'): name('/Type1'),
                                         name('/BaseFont'): name(font)})
            for key, font in (('/F1', '/Helvetica'), ('/F2', '/Helvetica-Bold'))
        })})
        content = ['0.03 0.36 0.37 rg']

        def text(y, size, value, *, bold=False):
            escaped = value.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            font = 'F2' if bold else 'F1'
            content.append(f'BT /{font} {size} Tf 1 0 0 1 48 {y} Tm ({escaped}) Tj ET')

        text(785, 25, heading, bold=True)
        text(754, 11, trace)
        content.append('0.03 0.36 0.37 RG 48 736 m 547 736 l S 0.10 0.15 0.23 rg')
        for index, line in enumerate(lines[start:start + 35]):
            text(708 - 18 * index, 12, line, bold=line.startswith(('Total ', 'Question ')))
        stream = DecodedStreamObject()
        stream.set_data('\n'.join(content).encode('ascii'))
        page.replace_contents(stream)


def build_marked_pdf(submission, row, question_rows, *, release_id, title, rubrics, paper_only=False):
    limits = upload_limits(split_batch=bool(submission.batch_id))
    path = stored_path(submission.original_file_path)
    with path.open('rb') as source:
        original = source.read(limits.max_batch_bytes + 1 if submission.batch_id else limits.max_upload_bytes + 1)
    maximum = limits.max_batch_bytes if submission.batch_id else limits.max_upload_bytes
    if not original or len(original) > maximum:
        raise ValueError('The original paper is empty or exceeds the upload size limit.')
    try:
        source_pdf = BytesIO(original)
        if not original.startswith(b'%PDF-'):
            source_pdf = BytesIO()
            with Image.open(BytesIO(original)) as image:
                if image.width * image.height > limits.max_image_pixels:
                    raise ValueError('The original image exceeds the upload pixel limit.')
                with image.convert('RGB') as rgb:
                    rgb.save(source_pdf, 'PDF', resolution=144, quality=95)
        reader = PdfReader(source_pdf)
        if reader.is_encrypted or len(reader.pages) != submission.page_count:
            raise ValueError('The original paper has an unexpected page count or is locked.')
        writer = PdfWriter()
        writer.add_metadata({'/Title': f'{title} - Released mark sheet'})
        student = _label(row['student_number'], submission.id)[:64]
        lines = [f'Student number   {student}', f"Total   {row['score']:g} / {row['max_score']:g}"]
        if paper_only:
            lines.append('Paper component only')
        lines.append('')
        for index, question in enumerate(question_rows, start=1):
            label = _label(question['question_number'], str(index))
            lines.append(f"Question {label}   {question['score']:g} / {question['max_score']:g}")
            criteria = {item['id']: item for item in rubrics[question['question_number']].get('criteria', [])}
            for criterion_index, (criterion, mark) in enumerate(
                (question.get('manual_criterion_marks') or {}).items(), start=1
            ):
                detail = criteria.get(criterion, {})
                label = _label(detail.get('title'), _label(criterion, f'Criterion {criterion_index}'))[:40]
                available = f" / {detail['points']:g}" if 'points' in detail else ''
                lines.append(f'    {label}   {mark:g}{available}')
        _write_mark_sheet(writer, 'Released mark sheet', f'Release {release_id}', lines)
        _keep_printable_markup(reader)
        writer.append(reader, import_outline=False, excluded_fields=('/AA', '/B'))
        writer.root_object.pop('/AcroForm', None)
        target = BytesIO()
        writer.write(target)
        return target.getvalue()
    except (PdfReadError, Image.DecompressionBombError) as error:
        raise ValueError('The original paper could not be read as a PDF or image.') from error
