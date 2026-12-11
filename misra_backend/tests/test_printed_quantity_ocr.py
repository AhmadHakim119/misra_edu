import unittest

import cv2
import numpy as np

from services.printed_quantity_ocr import _references, recover_printed_quantity


def make_box(*labels):
    bank_labels, masks, ratios = _references()
    blank = np.full((112, 230, 3), 255, dtype=np.uint8)
    blank[[0, -1]] = 25
    blank[:, [0, -1]] = 25
    paper = blank.copy()
    left = 25
    for label in labels:
        indices = np.flatnonzero(bank_labels == label)
        index = indices[1] if label == 'N' else indices[0]
        ratio = ratios[index]
        height = 20 if ratio < 3 else 3
        width = max(2, round(height * ratio))
        bitmap = cv2.resize(masks[index], (width, height)) > .4
        top = 33 - height // 2
        paper[top:top + height, left:left + width][bitmap] = (28, 50, 118)
        left += width + 7
    return paper, blank


class PrintedQuantityTests(unittest.TestCase):
    def test_recovers_visible_numeral_and_minus_when_ocr_omits_them(self):
        paper, blank = make_box('−', '٤', 'N')
        original = paper.copy()
        for baseline in ('N', '-ξ N', r'-\u00b5 N'):
            with self.subTest(baseline=baseline):
                self.assertEqual(recover_printed_quantity(baseline, paper, blank), '−٤ N')
        np.testing.assert_array_equal(paper, original)

    def test_valid_number_wrong_unit_or_extra_writing_keeps_the_provider_read(self):
        paper, blank = make_box('٤', 'N')
        for text in ('٢ N', 'J', '− N', 'N is the force'):
            with self.subTest(text=text):
                self.assertIsNone(recover_printed_quantity(text, paper, blank))
        for labels in (('N',), ('t', 'N'), ('٤', '٢', 'N')):
            with self.subTest(labels=labels):
                self.assertIsNone(recover_printed_quantity('N', *make_box(*labels)))

    def test_red_marks_and_multi_line_work_stay_out_of_recovery(self):
        paper, blank = make_box('٤', 'N')
        red_marks = paper.copy()
        red_marks[25:29, 5:14] = (150, 30, 30)
        self.assertIsNone(recover_printed_quantity('N', red_marks, blank))
        paper[84:92, 42:51] = 40
        self.assertIsNone(recover_printed_quantity('N', paper, blank))


if __name__ == '__main__':
    unittest.main()
