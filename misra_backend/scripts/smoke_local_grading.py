"""Run one synthetic answer through local grading and verification in SQLite.

From misra_backend: python -m scripts.smoke_local_grading --mode image_text
"""

import argparse
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('text_only', 'image_text'), default='image_text')
    parser.add_argument('--case', choices=('force', 'worked'), default='force')
    parser.add_argument('--answer-box', action='store_true', help='Use an original page and a confirmed answer crop')
    parser.add_argument('--url', default='http://127.0.0.1:11434', help='Ollama loopback address')
    args = parser.parse_args()
    if args.answer_box and args.mode != 'image_text':
        parser.error('--answer-box requires image_text mode')
    os.environ.update(DB_URL='sqlite://', LOCAL_AI_BASE_URL=args.url, PYTHON_DOTENV_DISABLED='1')

    from PIL import Image, ImageDraw, ImageFont
    from database import Base, SessionLocal, engine
    from models import Answer, AnswerSource, Exam, GradingRun, ProcessingJob, Question, RubricVersion, Submission
    from services.answer_area_service import OPERATION, document_hash, source_signature
    from services.grading_control import grading_checkpoint
    from services.grading_service import process_grading
    from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope
    from services.inference_service import LocalInferenceError, _ollama_json

    logging.basicConfig(level=logging.INFO, format='%(message)s')
    if args.case == 'worked':
        question = 'A 2 kg body starts at rest. A force of 4 N acts over 3 m. Find its final speed and show your work.'
        reference = 'Use the work-energy theorem: W = Fd = 12 J = (1/2)mv^2, so v = sqrt(12) = 3.46 m/s.'
        criteria = [('principle', 'Uses the work-energy theorem or another valid method.'),
                    ('substitution', 'Correctly finds the work as 12 J or equivalent intermediate result.'),
                    ('result', 'Calculates a final speed of approximately 3.46.'),
                    ('units', 'Expresses the final speed in m/s.')]
        response = 'Work-energy theorem: W = Fd = 4 x 3 = 12 J.\n12 J = (1/2) x 2 kg x v^2.\nv = sqrt(12) = 3.46 m/s.'
        rubric = {'max_score': 4, 'scoring_contract': 'exact', 'reference_context': reference, 'criteria': [
            {'id': key, 'title': label, 'description': label, 'points': 1,
             'scoring_type': 'binary', 'partial_credit_allowed': False} for key, label in criteria]}
    else:
        question = 'A 2 kg body accelerates at 2 m/s^2. Find the force.'
        rubric = {'max_score': 2, 'criteria': [{'id': 'force', 'description':
            'Apply F = ma and give the correct force in newtons.', 'points': 2}],
            'reference_context': 'F = (2 kg)(2 m/s^2) = 4 N.'}
        response = 'F = ma = 2 kg x 2 m/s^2 = 4 N.'
    expected_score = rubric['max_score']
    profile = local_profile(FULL_LOCAL_PROFILE)
    role = 'vision_grading' if args.mode == 'image_text' else 'grading'
    model = profile['tasks'][role]['model']
    started = perf_counter()
    token = grading_checkpoint.set(lambda **kwargs: None)
    block_hosted = AssertionError('Synthetic smoke must use only the local Ollama endpoint.')
    try:
        with TemporaryDirectory() as directory, SessionLocal() as db, profile_scope(profile), \
                patch('services.grading_service.generate', side_effect=block_hosted), \
                patch('services.inference_service.gemini_generate', side_effect=block_hosted), \
                patch('services.inference_service.complete_openrouter', side_effect=block_hosted), \
                patch('services.inference_service.complete_routed', side_effect=block_hosted):
            installed = _ollama_json('/api/tags', timeout=5)
            if model not in {item['name'] for item in installed['models']}:
                raise ValueError(f'Install {model} before running this smoke.')
            page = Path(directory) / 'synthetic.png'
            dimensions = (790, 1024) if args.answer_box else (760, 260)
            with Image.new('RGB', dimensions, 'white') as image:
                draw = ImageDraw.Draw(image)
                if args.answer_box:
                    draw.text((32, 80), 'Synthetic physics exam - show your work', fill='black')
                font = ImageFont.load_default(size=30)
                draw.text((65, 280) if args.answer_box else (32, 85), response, fill='black', font=font)
                image.save(page)

            Base.metadata.create_all(engine)
            initial_text = 'Incomplete synthetic extraction.' if args.answer_box else response
            submission = Submission(id='submission', institution_id='synthetic', exam_id='exam',
                                    original_file_path=str(page), page_count=1)
            source = AnswerSource(id='source', answer_id='answer', page_index=0, segment_index=0,
                                  extracted_text=initial_text, ocr_segment={})
            db.add_all([
                Exam(id='exam', institution_id='synthetic', course_id='course', title='Synthetic physics'),
                Question(id='question', institution_id='synthetic', exam_id='exam', question_number='1',
                         question_text=question, max_score=expected_score,
                         order_index=0, rubric_json=rubric, active_rubric_version_id='rubric'),
                RubricVersion(id='rubric', question_id='question', version_number=1, status='approved', rubric_json=rubric),
                submission,
                Answer(id='answer', institution_id='synthetic', submission_id='submission', question_id='question',
                       raw_ocr_text=initial_text, ocr_legibility='clear'),
                source,
            ])
            if args.answer_box:
                db.add(ProcessingJob(id='confirmed-box', institution_id='synthetic', submission_id=submission.id,
                    job_type='ocr_submission', status='completed', payload={
                        'operation': OPERATION, 'source_id': source.id, 'source_signature': source_signature(source),
                        'document_sha256': document_hash(submission),
                        'bounding_box': {'x': .04, 'y': .23, 'width': .9, 'height': .52},
                        'area_confirmation': {'confirmed': True, 'revision_number': 1, 'text': response,
                                              'confirmed_by': 'synthetic', 'confirmed_at': '2026-01-01T00:00:00Z'},
                    }))
            db.commit()
            process_grading('answer', db, mode=args.mode)
            run = db.query(GradingRun).one()
            verification = run.response_json['verification']
            images = verification['inference']['image_count']
            print(json.dumps({'case': args.case, 'mode': args.mode, 'answer_box': args.answer_box,
                              'images_verified': images, 'model': run.model_name, 'score': float(run.score),
                              'expected_score': expected_score, 'saved_runs': 1, 'needs_review': run.needs_review,
                              'verification_status': verification['status'],
                              'seconds': round(perf_counter() - started, 2)}))
            expected_images = (2 if args.answer_box else 1) if args.mode == 'image_text' else 0
            return int(run.score != expected_score or not run.needs_review or images != expected_images)
    except (LocalInferenceError, OSError, ValueError) as error:
        parser.exit(1, f'Synthetic {args.mode} smoke failed on {model}: {error}\n')
    finally:
        grading_checkpoint.reset(token)


if __name__ == '__main__':
    raise SystemExit(main())
