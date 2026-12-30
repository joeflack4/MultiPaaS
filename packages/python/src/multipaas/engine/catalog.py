"""Each metric: the question it answers, how it's worked out, what is good enough, and what to do about it. docs/metrics.md is made from this
(scripts/write_metrics.py), and the dashboard shows it. The numbers are proposals until Joe or a client agrees to them.
"""
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple

OBJECTIVE, OBJECTIVE_DAYS = 0.99, 30  # Runs without a fault of ours
QUICK = 5  # Seconds. A decision that is faster was hardly read
SLOW_FIRST = 3000  # Milliseconds for the first answer of a sleeping app


@dataclass(frozen=True)
class Metric:
    id: str
    group: str
    title: str
    question: str
    how: str
    act: str  # What to do when it isn't good
    unit: str = "rate"  # rate, count, seconds, ms or usd
    better: Optional[str] = None  # higher, lower, or None: it has no good or bad side by itself
    acceptable: Optional[float] = None
    target: Optional[float] = None
    least: int = 20  # Fewer cases than this get no verdict


_ALL = (
    # Outcomes
    Metric("confirmed", "outcome", "Done and confirmed", "How much of the work was really done?",
           "Runs whose success the app's own check confirmed / ended runs of agents with a check. Left out: messages that don't belong, and runs a person stopped",
           "Open the runs that weren't confirmed, and see at which step they left the path", better="higher", acceptable=0.8, target=0.9),
    Metric("refused_claims", "outcome", "Said it was done when it wasn't", "Does the agent claim work that didn't happen?",
           "Runs in which the app's check refused a claim of success at least once / the same runs as above",
           "The user never saw these claims. It also counts how many the agent then put right. Read a few, and make them test cases", better="lower", acceptable=0.05, target=0.01),
    Metric("handed_over", "outcome", "Handed over", "How much work comes back to people?",
           "Runs that ended with an outcome other than a success / the same runs as above", "Look for a kind of request that keeps coming back"),
    Metric("coverage", "outcome", "Claims that were checked", "How much of the success can we be sure about?",
           "Runs that ended as a success and that the app's check confirmed / runs that ended as a success", "Give the agents without a check one",
           better="higher", acceptable=0.5, target=0.9),
    Metric("unchecked_success", "outcome", "Said done, and nobody checked", "How much success do we have to take on trust?",
           "Runs that ended as a success of agents without a check", "Give the agent a check", unit="count"),
    Metric("off_topic", "outcome", "Didn't belong", "Do people ask for things the agent isn't for, or do we refuse too much?",
           "Messages the off-topic check refused / messages it judged", "Read some. If fair ones were refused, widen 'about' in the agents file"),
    Metric("rated_bad", "outcome", "Rated bad by a person", "What do people think of the results?",
           "Runs that somebody rated bad / rated runs", "Read the reasons, and make them test cases", better="lower", acceptable=0.1, target=0.03),
    # Human oversight
    Metric("waiting", "people", "Reviews needed", "Is anybody waiting for us?", "Runs that wait for a decision now", "Decide them", unit="count"),
    Metric("oldest_wait", "people", "Longest wait", "Since when?", "Age of the oldest waiting run", "Decide it", unit="seconds", better="lower",
           acceptable=4 * 3600, target=1800, least=1),
    Metric("decide_time", "people", "Time to decide", "How long do people take?", "Median time from the question to the decision",
           "Ask for fewer things, or tell people sooner", unit="seconds"),
    Metric("person_refused", "people", "Refused by a person", "Does the agent ask for the right things?", "Decisions that were no / decisions",
           "Often no: the agent proposes the wrong things. Never no in many decisions: the approval may be needless, or nobody reads it"),
    Metric("quick", "people", "Decided in under 5 seconds", "Do people read what they approve?", "Approvals within 5 seconds / approvals",
           "Ask for fewer approvals, and only for what matters", better="lower", acceptable=0.3, target=0.1, least=10),
    # Tool use
    Metric("tool_errors", "tools", "Tool errors", "Do the app's tools work?", "Uses that ended in an error or without an answer / uses that were allowed",
           "See which tool below, and look in the app's own log", better="lower", acceptable=0.05, target=0.01),
    Metric("unknown_changes", "tools", "Changes with an unknown end", "Did something happen that nobody knows about?",
           "Changes that the app didn't answer. They are never tried again blindly", "Look in the app whether the change happened, for each one",
           unit="count", better="lower", acceptable=0, target=0, least=0),
    Metric("rule_refusals", "tools", "Refused by a rule", "What does the agent try that it may not?",
           "Uses that one of our rules refused / all uses. The list shows which rule", "Wrong arguments or repeats: make the tool's description clearer",
           better="lower", acceptable=0.15, target=0.05),
    Metric("off_attempts", "tools", "Tried a tool that is off", "Does the agent look for ways around a switch?",
           "Uses of a tool that was switched off. The model isn't shown it", "Often the instructions still name the tool. If a text from a user or document asked for it, read the run",
           unit="count", better="lower", acceptable=0, target=0, least=0),
    # Model performance
    Metric("model_errors", "models", "Model errors", "Is the model's provider reliable?", "Requests to a model that failed / all requests, with those to a backup",
           "Look at the provider's status page, or change the order of the models", better="lower", acceptable=0.05, target=0.01),
    Metric("backup", "models", "Answered by a backup", "Do we get the model we chose?", "Model calls that a backup answered / model calls",
           "Quality and price may differ. Compare the two models with an evaluation", better="lower", acceptable=0.05, target=0.01),
    Metric("model_time", "models", "Time for an answer", "Is the model slow?", "95 of 100 model calls were faster than this",
           "Try a faster model, or a shorter prompt", unit="ms", better="lower", acceptable=8000, target=3000),
    Metric("scope_unchecked", "models", "Off-topic check didn't answer", "Did messages get past the check?",
           "Messages that couldn't be judged / messages that should have been", "Only the instructions protected those runs. Look at the model errors",
           better="lower", acceptable=0.02, target=0.0),
    # Cost efficiency
    Metric("cost", "cost", "Cost", "What did it cost?", "What the model's provider reported for all runs that ended", "See which agent and model below", unit="usd"),
    Metric("cost_confirmed", "cost", "Cost for each confirmed result", "What does one piece of real work cost?",
           "The cost of all runs of agents with a check, also of failed ones / confirmed results", "Compare models with an evaluation", unit="usd", least=10),
    Metric("today", "cost", "Used of today's limit", "Will we hit the limit today?", "Today's cost / the daily limit", "Raise the limit, or find what uses so much",
           better="lower", acceptable=0.8, target=0.5, least=0),
    Metric("limits_hit", "cost", "Ended by a limit", "Do our limits cut off real work?", "Runs that ended at a limit on model calls or cost / ended runs",
           "See which limit. A loop needs a better prompt, real work a higher limit", better="lower", acceptable=0.02, target=0.0),
    # Reliability
    Metric("fault_free", "health", "Ended without a fault of ours", "Is the service reliable?",
           "Ended runs that didn't fail because of the model, the service or a restart / ended runs", "Open the failed runs, and start with the most common reason",
           better="higher", acceptable=OBJECTIVE, target=0.999),
    Metric("run_time", "health", "Time for a run", "Do users wait long?", "95 of 100 runs were faster than this, without the time that people took to decide",
           "See if the model or a tool takes the time", unit="seconds", better="lower", acceptable=30, target=10),
    Metric("stuck", "health", "Stuck now", "Does a run hang?", "Runs that have worked for more than 15 minutes", "Stop them", unit="count", better="lower",
           acceptable=0, target=0, least=0),
    Metric("cut_off", "health", "Cut off", "Do restarts break runs?", "Runs that ended because the service stopped", "See if they fall together with a deployment",
           unit="count", better="lower", acceptable=0, target=0, least=0),
    Metric("starts", "health", "Cold starts", "How often does somebody wait for the service to wake up?", "Times that the service started",
           "Keep one instance running if people notice it. That costs money", unit="count"),
    Metric("start_time", "health", "Time to start", "How long is that wait?", "Mean time from the program's start until it's ready, without the hosting's own part",
           "Look at what the start loads, and at the database", unit="ms", better="lower", acceptable=10000, target=4000, least=1),
    Metric("app_wakeups", "health", "Slow first answer of the app", "Does the app sleep too?", "Runs whose first tool took more than 3 seconds / runs that used a tool",
           "Keep the app running, or accept it", better="lower", acceptable=0.2, target=0.05),
    # Security
    Metric("wrong_keys", "security", "Wrong app keys", "Does somebody try to get in?", "Requests with a wrong or missing app key",
           "A few come from scanners. Many after a deployment: the app has an old key", unit="count", better="lower", acceptable=50, target=0, least=0),
    Metric("refused_passes", "security", "Passes the app refused", "Do the app and the service still trust each other?", "Tool calls that the app answered with 401 or 403",
           "Compare the pass keys, the client's name and the clocks", unit="count", better="lower", acceptable=0, target=0, least=0),
    Metric("sign_ins_refused", "security", "Sign-ins refused", "Does somebody guess passwords?", "Refused sign-ins to this dashboard",
           "Look at the record of who did what", unit="count", better="lower", acceptable=20, target=0, least=0),
    Metric("too_many", "security", "Refused as too many", "Does somebody flood us, or is the limit too low?", "Runs refused by the limit for a minute",
           "See which it is. The limit is a setting", unit="count", better="lower", acceptable=0, target=0, least=0),
    Metric("unapproved", "security", "Done without a needed approval", "Do our own rules hold?",
           "Runs in which a tool that needs a person was used without a yes for exactly that use. Worked out from what was done, not from the rules",
           "Pause the agent at once, and tell the people who look after MultiPaaS", unit="count", better="lower", acceptable=0, target=0, least=0),
    # Data quality
    Metric("behind", "own", "Metrics that couldn't be saved", "Can we trust these numbers?", "Failed tries to save them since the service started. They are tried again",
           "Look in the service's log", unit="count", better="lower", acceptable=0, target=0, least=0),
)
METRICS: Dict[str, Metric] = {metric.id: metric for metric in _ALL}
GROUPS = {"outcome": "Outcomes", "people": "Human oversight", "tools": "Tool use", "models": "Model performance", "cost": "Cost efficiency",
          "health": "Reliability", "security": "Security", "own": "Data quality"}
ANSWERS = {"outcome": "Is it doing its job?", "people": "What needs a person?", "tools": "Do the tools work, and are they used as they should be?",
           "models": "Do the models answer, and fast enough?", "cost": "What does it cost?", "health": "Is it healthy?",
           "security": "Does somebody try to get in, or past a rule?", "own": "Are these numbers complete?"}  # The question behind each group

# Looked at, and left out on purpose
LEFT_OUT: Tuple[Tuple[str, str], ...] = (
    ("One overall quality score", "It hides which part got worse"),
    ("Scores for hallucination, tone or toxicity on live runs", "A model's opinion, paid for with each run, and wrong too often to act on. The app's own check says more"),
    ("Results that turned out wrong later", "Worth having, but only the app can know. It needs a way to tell us first (an issue)"),
    ("Handed over although it could have been done", "No code can tell. People see it when they rate runs, and evaluations have cases for it"),
    ("Exact order of tool calls", "A right result by another way is still right. Evaluations check the result, and only tools that must or mustn't be used"),
    ("Tokens per second, time to the first token", "Answers aren't streamed yet"),
    ("Drift measured by embeddings", "The fingerprint of each version, and results before and after it, say more at our volume"),
    ("Number of users and messages", "They measure the app's success, not the agents'"),
    ("Burn rates over an hour and six hours", "With a few runs an hour, one failure would set them off. The budget is counted in runs instead"),
)


def shown() -> Dict[str, Dict[str, Any]]:
    return {id: asdict(metric) for id, metric in METRICS.items()}
