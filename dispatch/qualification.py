from stock.sampling import assess_sheet
from workbench.storage import DomainError


class CandidateInputError(DomainError):
    def __init__(self, message):
        super().__init__('invalid_candidates', message)


def qualify_candidates(db, booklet, candidates):
    for sheet in candidates:
        try:
            assessment = assess_sheet(db, booklet.batch, sheet, booklet.booklet_type)
        except DomainError as error:
            if error.code != 'unknown_sheet':
                raise
            raise CandidateInputError(str(error)) from error
        if not assessment.qualified:
            raise CandidateInputError(f'Sheet {sheet} fails qualification: {assessment.reason}')
    return candidates
