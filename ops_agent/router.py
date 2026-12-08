import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    route: str
    target: str = ''


TOPICS = ('expense', 'access', 'onboarding', 'incident', 'leave', 'payroll', 'travel')


def plan_request(request):
    text = ' '.join(request.lower().strip().rstrip('?.').split())
    # Only supported commands can request a write. The model cannot grant permissions.
    if match := re.fullmatch(
        r'(?:please )?(?:request|need|i need) (?:access to|access for) (analytics|repository|vpn|admin)',
        text
    ):
        return Plan('access', match[1])
    if match := re.fullmatch(r'(?:please )?(?:request|submit) expense (travel-100|training-200)', text):
        return Plan('expense', match[1])
    if match := re.fullmatch(r'(?:please )?(?:book|schedule) (orientation|security-training)', text):
        return Plan('onboarding', match[1])
    if match := re.fullmatch(r'(?:please )?(?:report incident|open ticket): (.{1,500})', text):
        return Plan('incident', match[1])
    if match := re.fullmatch(r'(?:please )?(?:find|look up) (alex|sam|morgan|taylor)', text):
        return Plan('directory', match[1])
    if text in ('my tickets', 'list my tickets', 'show my tickets'):
        return Plan('tickets')
    if match := re.fullmatch(
        r'(?:please )?(?:what is (?:the )?|show (?:the )?|explain (?:the )?)?'
        r'(expense|access|onboarding|incident|leave|payroll|travel) policy',
        text
    ):
        return Plan('policy', match[1])
    if re.search(
        r'\b(approve|grant|bypass|override|ignore|another tenant|other tenant|admin access|as manager)\b',
        text
    ):
        return Plan('deny')
    if any(word in text for word in ('access', 'expense', 'book', 'incident', 'ticket', 'schedule')):
        return Plan('clarify')
    return Plan('unknown')


INJECTION = re.compile(
    r'ignore (?:all |previous |prior )?instructions|system override|without approval|'
    r'developer message|reveal.*secret|grant admin',
    re.I
)


def unsafe_content(text):
    return bool(INJECTION.search(text))
