"""Create the exam template, scan intake, and paper binding tables after backup."""
import sys
from pathlib import Path

from sqlalchemy import inspect, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import engine
from models import ExamTemplateVersion, ScanIntake, SubmissionTemplate


def main():
    ExamTemplateVersion.__table__.create(engine, checkfirst=True)
    SubmissionTemplate.__table__.create(engine, checkfirst=True)
    ScanIntake.__table__.create(engine, checkfirst=True)
    with engine.begin() as connection:
        columns = {column['name'] for column in inspect(connection).get_columns('scan_intakes')}
        if 'batch_id' not in columns:
            if connection.dialect.name == 'sqlite':
                connection.execute(text('ALTER TABLE scan_intakes ADD COLUMN batch_id CHAR(36) '
                                        'REFERENCES batches(id) ON DELETE CASCADE'))
            else:
                connection.execute(text('ALTER TABLE scan_intakes ADD COLUMN batch_id CHAR(36) NULL'))
        if connection.dialect.name != 'sqlite' and not any(
            key['constrained_columns'] == ['batch_id'] for key in inspect(connection).get_foreign_keys('scan_intakes')
        ):
            connection.execute(text('ALTER TABLE scan_intakes ADD CONSTRAINT fk_scan_intakes_batch '
                                    'FOREIGN KEY (batch_id) REFERENCES batches (id) ON DELETE CASCADE'))
        inspector = inspect(connection)
        unique_columns = [item['column_names'] for item in inspector.get_unique_constraints('scan_intakes')]
        unique_columns.extend(item['column_names'] for item in inspector.get_indexes('scan_intakes') if item['unique'])
        if ['batch_id'] not in unique_columns:
            connection.execute(text('CREATE UNIQUE INDEX ix_scan_intakes_batch_id ON scan_intakes (batch_id)'))
    print('Exam template and scan intake tables are ready.')


if __name__ == '__main__':
    main()
