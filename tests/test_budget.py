"""Tests for budget.py on a made-up budget whose taxes are worked out by hand. Nothing here is real."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import budget

# Salary 60,000; 401(k) 10,000; HSA limit 4,000 with 1,000 from the employer, so 3,000 by payroll;
# premium 100 a month (1,200 a year). Two federal brackets: 10% from 0 and 20% from 10,000.
#   taxable wages   60,000 - 10,000 - 3,000 - 1,200 = 45,800
#   federal taxable 45,800 - 15,800 = 30,000; tax 30,000 x 10% + 20,000 x 10% = 5,000
#   FICA wages      60,000 - 3,000 - 1,200 = 55,800; Social Security 3,459.60; Medicare 809.10
#   Illinois        (45,800 - 2,800) x 4.95% = 2,128.50
#   total taxes 11,397.20; take-home 45,800 - 11,397.20 = 34,402.80
#   match           min(10,000, 6% of 60,000) x 50% = 1,800
BUDGET = """
[income]
salary = 60_000
retirement_401k = 10_000
roth_ira = 6_000
hdhp_premium_monthly = 100
commuter_benefit_cap_monthly = 50

[hsa]
limit = 4_000
employer = 1_000

[employer_match]
rate = 0.5
cap_share_of_salary = 0.06

[tax]
federal_standard_deduction = 15_800
social_security_rate = 0.062
social_security_wage_base = 200_000
medicare_rate = 0.0145
illinois_rate = 0.0495
illinois_exemption = 2_800
federal_brackets = [[0, 0.10], [10_000, 0.20]]
"""
LINES = [
    ("Taxes", "Federal income tax", "Necessary", 'from = "federal_income_tax"'),
    ("Taxes", "Social Security", "Necessary", 'from = "social_security"'),
    ("Taxes", "Medicare", "Necessary", 'from = "medicare"'),
    ("Taxes", "Illinois income tax", "Necessary", 'from = "illinois_income_tax"'),
    ("Pre-tax savings", "401(k)", "Necessary", 'from = "retirement_401k"'),
    ("Pre-tax savings", "HSA", "Necessary", 'from = "hsa"'),
    ("After-tax savings", "Roth IRA", "Necessary", 'from = "roth_ira"'),
    ("Health", "HDHP premium", "Necessary", 'from = "hdhp_premium"'),
    ("Housing", "Rent", "Necessary", "monthly = 1_500"),
    ("Transportation", "CTA 30-day pass", "Necessary", "monthly = 75"),
    ("Transportation", "Employer commuter benefit", "Necessary", 'from = "commuter_benefit"\ncovers = "CTA 30-day pass"'),
    ("Food", "Dining out", "Discretionary", "monthly = 200"),
    ("Surplus", "Unallocated", "Surplus", 'from = "surplus"'),
]


def budget_file(tmp_path: Path, lines=LINES, inputs: str = BUDGET) -> Path:
    """A budget.toml with the inputs above and the given (group, item, class, amount) lines."""
    blocks = [f'[[line]]\ngroup = "{group}"\nitem = "{item}"\nclass = "{kind}"\n{amount}\n'
              for group, item, kind, amount in lines]
    path = tmp_path / "budget.toml"
    path.write_text(inputs + "\n" + "\n".join(blocks), encoding="utf-8")
    return path


def test_the_tax_calculation_matches_the_hand_worked_numbers(tmp_path):
    calc = budget.tax_calculation(budget.load(budget_file(tmp_path)))
    expected = {
        "hsa_payroll": 3_000, "taxable_wages": 45_800, "federal_taxable_income": 30_000,
        "federal_income_tax": 5_000, "fica_wages": 55_800, "social_security": 3_459.60, "medicare": 809.10,
        "illinois_income_tax": 2_128.50, "total_taxes": 11_397.20, "take_home": 34_402.80, "employer_match": 1_800,
    }
    assert {key: calc[key] for key in expected} == pytest.approx(expected)


@pytest.mark.parametrize("salary", [0, 3_000])  # below the 4,200 of payroll HSA and premium
def test_a_salary_below_the_payroll_deductions_has_no_negative_tax(tmp_path, salary):
    calc = budget.tax_calculation(budget.load(budget_file(tmp_path, inputs=BUDGET.replace("salary = 60_000", f"salary = {salary}"))))
    assert [calc[key] for key in ("fica_wages", "social_security", "medicare", "total_taxes")] == [0, 0, 0, 0]


@pytest.mark.parametrize(("taxable", "tax"), [(0, 0), (5_000, 500), (10_000, 1_000), (30_000, 5_000)])
def test_federal_brackets_are_progressive(taxable, tax):
    assert budget.federal_income_tax(taxable, [[0, 0.10], [10_000, 0.20]]) == pytest.approx(tax)


def test_the_lines_add_up_to_gross_and_the_surplus_takes_the_rest(tmp_path):
    plan = budget.load(budget_file(tmp_path))
    lines = budget.line_items(plan).set_index("item")
    assert lines.loc["Federal income tax", "monthly"] == pytest.approx(5_000 / 12)
    assert lines.loc["HSA", "monthly"] == 250.0
    assert lines.loc["Employer commuter benefit", "monthly"] == -50.0  # the cap, not the 75 pass
    assert lines["monthly"].sum() == pytest.approx(5_000.00)
    assert lines["annual"].sum() == pytest.approx(60_000.00)
    assert lines.loc["Rent", "share"] == pytest.approx(0.3)


def test_the_summaries(tmp_path):
    plan = budget.load(budget_file(tmp_path))
    lines = budget.line_items(plan)
    split, pay = budget.summary_by_class(plan, lines)
    split, pay = split.set_index("label")["monthly"], pay.set_index("label")["monthly"]
    surplus = lines.set_index("item").loc["Unallocated", "monthly"]
    assert split["Discretionary"] == 200.0
    assert split["Total allocated (equals gross)"] == pytest.approx(5_000.0)
    assert pay["Paycheck take-home (after taxes and pre-tax deductions)"] == pytest.approx(2_866.9)  # 34,402.80 / 12
    assert pay["Your saving (401(k), HSA, Roth IRA and surplus)"] == pytest.approx(10_000 / 12 + 250 + 500 + surplus)
    assert pay["Employer contributions (401(k) match and HSA)"] == pytest.approx(2_800 / 12)
    assert pay["Employer commuter benefit (tax-free, on top of gross)"] == 50.0
    groups = budget.summary_by_group(lines, 5_000)
    assert groups["label"].tolist() == ["Taxes", "Pre-tax savings", "After-tax savings", "Health", "Housing",
                                        "Transportation", "Food", "Surplus", "Total"]
    assert groups.set_index("label").loc["Transportation", "monthly"] == 25.0


def test_an_overspent_budget_has_a_negative_surplus(tmp_path):
    lines = [*LINES[:-1], ("Housing", "Penthouse", "Discretionary", "monthly = 9_000"), LINES[-1]]
    frame = budget.line_items(budget.load(budget_file(tmp_path, lines))).set_index("item")
    assert frame.loc["Unallocated", "monthly"] < 0


@pytest.mark.parametrize(
    ("lines", "inputs", "message"),
    [
        (LINES, BUDGET.replace("roth_ira = 6_000\n", ""), r"\[income\] needs roth_ira"),
        ([*LINES, ("Food", "Coffee", "Necessary", 'monthly = 5\nfrom = "roth_ira"')], BUDGET, "not both"),
        ([*LINES, ("Food", "Coffee", "Necessary", "")], BUDGET, "not both"),
        ([*LINES, ("Food", "Coffee", "Treats", "monthly = 5")], BUDGET, "class must be"),
        ([*LINES, ("Food", "Coffee", "Necessary", 'from = "lottery"')], BUDGET, "from must be"),
        ([*LINES, ("Surplus", "Second surplus", "Surplus", 'from = "surplus"')], BUDGET, "exactly one"),
        ([(g, i, c, a.replace("CTA 30-day pass", "Metra")) for g, i, c, a in LINES], BUDGET, "covers must name"),
        (LINES, BUDGET.replace("[[0, 0.10]", "[[100, 0.10]"), "starting at"),
        (LINES, BUDGET.replace("[10_000, 0.20]", "[0, 0.20]"), "from the lowest up"),
        (LINES, BUDGET.replace("[10_000, 0.20]", "[10_000, 20]"), "rate is a fraction"),
        (LINES, BUDGET.replace("salary = 60_000", 'salary = "60k"'), r"\[income\] salary must be a number"),
        (LINES, BUDGET.replace("roth_ira = 6_000", "roth_ira = -1"), "zero or more"),
        (LINES, BUDGET.replace("medicare_rate = 0.0145", "medicare_rate = 1.45"), "medicare_rate is a fraction"),
        (LINES, BUDGET.replace("employer = 1_000", "employer = 5_000"), "employer can't be more than the limit"),
        ([*LINES, ("Food", "Coffee", "Necessary", 'monthly = "five"')], BUDGET, "monthly must be a number"),
        ([*LINES, ("Food", "Coffee", "Necessary", "monthly = nan")], BUDGET, "monthly must be a number"),
        ([*LINES, ("Food", "Coffee", "Necessary", "monthly = inf")], BUDGET, "monthly must be a number"),
        (LINES, BUDGET.replace("salary = 60_000", "salary = nan"), r"\[income\] salary must be a number"),
        (LINES, BUDGET.replace("[10_000, 0.20]", "[inf, 0.20]"), "federal_brackets is a list"),
        (LINES, BUDGET + '\n[[line]]\ngroup = "Food"\nitem = 401\nclass = "Necessary"\nmonthly = 5\n', r"\(401\): item must be text"),
        (LINES, BUDGET + '\n[[line]]\ngroup = "Food"\nitem = ["Tea"]\nclass = "Necessary"\nmonthly = 5\n', "item must be text"),
        (LINES, BUDGET + '\n[[line]]\ngroup = 5\nitem = "Tea"\nclass = "Necessary"\nmonthly = 5\n', r"\(Tea\): group must be text"),
        ([*LINES, ("Food", "Tea", "Necessary", "monthly = 5\nnote = 5")], BUDGET, r"\(Tea\): note must be text"),
        ([*LINES, ("Pre-tax savings", "Copy", "Necessary", 'from = "retirement_401k"')], BUDGET,
         r"401\(k\) and Copy both take retirement_401k"),
        (LINES, BUDGET + "\nnot toml at all", "isn't valid TOML"),
        (LINES, "income = 5\n" + BUDGET[BUDGET.index("[hsa]"):], r"write income as one \[income\] table"),
        (LINES, BUDGET.replace("[hsa]", "[[hsa]]"), r"write hsa as one \[hsa\] table"),
        (LINES, BUDGET.replace("[[0, 0.10], [10_000, 0.20]]", "5"), "federal_brackets is a list"),
        ([], BUDGET + '\n[line]\ngroup = "Food"\nitem = "Coffee"\n', r"\[\[line\]\] header, with two brackets"),
        (LINES, BUDGET + '\n[adjustment]\nitem = "Rent"\nmonths = [6]\nadd = 5\n', r"\[\[adjustment\]\] header, with two brackets"),
        (LINES, BUDGET + '\n[class]\nname = "Surplus"\n', r"\[\[class\]\] header, with two brackets"),
        (LINES, 'class = ["Surplus"]\n' + BUDGET, r"\[\[class\]\] header, with two brackets"),
    ],
)
def test_problems_in_the_file_are_named(tmp_path, lines, inputs, message):
    with pytest.raises(budget.BudgetError, match=message):
        budget.load(budget_file(tmp_path, lines, inputs))


@pytest.mark.parametrize("encoding", ["cp1252", "utf-16"])
def test_a_file_saved_in_another_encoding_is_named(tmp_path, encoding):
    path = budget_file(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("Dining out", "Cafés"), encoding=encoding)
    with pytest.raises(budget.BudgetError, match="budget.toml isn't saved as UTF-8 text"):
        budget.load(path)


def test_the_example_budget_loads_and_balances():
    plan = budget.load(budget.BUDGET_EXAMPLE)
    lines = budget.line_items(plan)
    assert lines["annual"].sum() == pytest.approx(plan["income"]["salary"])
    assert set(lines["class"]) == set(budget.CLASSES)


def scripted(answers: dict[str, str]):
    """A prompt that answers each question by the first key found in it, and presses Enter otherwise."""
    asked: list[str] = []

    def prompt(question: str) -> str:
        asked.append(question)
        for key, answer in answers.items():
            if key in question:
                answers.pop(key)  # each scripted answer is used once
                return answer
        return ""

    return prompt, asked


def test_the_written_file_loads_back_the_same(tmp_path):
    plan = budget.load(budget.BUDGET_EXAMPLE)
    budget.save(plan, tmp_path / "budget.toml")
    assert budget.load(tmp_path / "budget.toml") == plan


def test_enter_everywhere_keeps_every_value():
    plan = budget.load(budget.BUDGET_EXAMPLE)
    prompt, asked = scripted({})
    assert budget.interview(plan, prompt, say=lambda *_: None) == plan
    assert any("Rent, monthly $ [1,800]" in question for question in asked)
    assert any("Groceries, monthly (an example amount) $" in question for question in asked)
    assert not any("Federal income tax" in question for question in asked)  # calculated, never asked


def test_answers_replace_the_defaults_and_new_lines_go_before_the_surplus():
    plan = budget.load(budget.BUDGET_EXAMPLE)
    prompt, _ = scripted({
        "Annual salary": "$123,456",
        "match: employer adds": "50%",
        "Social Security rate": "6.2",
        "Rent, monthly": "oops",  # refused, asked again
        "Rent, monthly ": "2,150.50",
        "New line item name": "Pet care",
        "Group": "Personal & household",
        "Necessary or Discretionary": "d",
        "Monthly": "60",
    })
    messages: list[str] = []
    result = budget.interview(plan, prompt, say=messages.append)
    assert result["income"]["salary"] == 123_456
    assert result["employer_match"]["rate"] == 0.5
    assert result["tax"]["social_security_rate"] == pytest.approx(0.062)
    assert {line["item"]: line.get("monthly") for line in result["line"]}["Rent"] == 2_150.5
    assert any("Type a number" in message for message in messages)
    assert [line["item"] for line in result["line"]][-2:] == ["Pet care", "Unallocated → taxable brokerage"]
    assert plan["income"]["salary"] == 100_000  # the starting budget isn't changed


def test_new_brackets_can_be_typed():
    plan = budget.load(budget.BUDGET_EXAMPLE)
    answers = iter(["n", "10", "20,000", "20", ""])
    brackets = budget.ask_brackets(plan["tax"]["federal_brackets"], prompt=lambda _: next(answers), say=lambda *_: None)
    assert brackets == [[0, 0.1], [20_000, 0.2]]


def test_a_budget_that_would_not_load_is_not_saved(tmp_path):
    plan = budget.load(budget.BUDGET_EXAMPLE)
    plan["line"] = [line for line in plan["line"] if line.get("from") != "surplus"]
    with pytest.raises(budget.BudgetError, match=r"^budget\.toml: exactly one"):  # its own name, not the trial's
        budget.save(plan, tmp_path / "budget.toml")
    assert not list(tmp_path.iterdir())


def test_lines_compare_with_a_category_by_name_unless_they_say_otherwise(tmp_path):
    lines = [
        *LINES[:-1],
        ("Food", "Groceries", "Necessary", "monthly = 300"),
        ("Food", "Bagel runs", "Discretionary", 'monthly = 40\ncategory = "dining"'),
        ("Housing", "Storage unit", "Necessary", "monthly = 60"),
        ("Housing", "Rent buffer", "Necessary", 'monthly = 20\ncategory = ""'),
        LINES[-1],
    ]
    plan = budget.load(budget_file(tmp_path, lines))
    by_category = budget.budget_by_category(plan).set_index("category")
    assert by_category.loc["housing", "monthly"] == 1_500  # Rent; the buffer opted out, storage has no default
    assert by_category.loc["groceries", "monthly"] == 300  # matched by its name
    assert by_category.loc["dining", "monthly"] == 40  # the bagels, by their own category
    assert by_category.loc["transit", "lines"] == "CTA 30-day pass, Employer commuter benefit"
    assert by_category.loc["transit", "monthly"] == 25  # 75 less the 50 cap
    assert "Federal income tax" not in " ".join(by_category["lines"])
    assert budget.uncompared_lines(plan) == ["Dining out", "Storage unit", "Rent buffer"]  # "Dining out" has no default


def test_the_interview_asks_a_category_only_for_lines_it_cannot_match(tmp_path):
    lines = [*LINES[:-1], ("Housing", "Storage unit", "Necessary", "monthly = 60"), LINES[-1]]
    plan = budget.load(budget_file(tmp_path, lines))
    prompt, asked = scripted({"Spending category for Storage unit": "nonsense",
                              "Spending category for Storage unit ": "housing"})
    result = budget.interview(plan, prompt, say=lambda *_: None)
    assert sum("Spending category for Storage unit" in question for question in asked) == 2  # refused, then accepted
    assert not any("Spending category for Rent" in question for question in asked)  # matched by name, never asked
    assert {line["item"]: line.get("category") for line in result["line"]}["Storage unit"] == "housing"
    budget.save(result, tmp_path / "saved.toml")
    assert 'category = "housing"' in (tmp_path / "saved.toml").read_text(encoding="utf-8")


def test_the_summary_can_be_written_to_a_file_on_windows(tmp_path):
    """Sent to a file there, Python writes in the Windows encoding, which has no arrow, and no
    airplane in a class of your own."""
    path = budget_file(tmp_path)
    classes = "".join(f'[[class]]\nname = "{name}"\n\n' for name in ("Necessary", "Fun \u2708", "Surplus"))
    path.write_text(path.read_text(encoding="utf-8").replace('"Discretionary"', '"Fun \u2708"') + "\n" + classes, encoding="utf-8")
    run = subprocess.run([sys.executable, "budget.py"], cwd=Path(budget.__file__).parent, capture_output=True, timeout=60,
                         env={**os.environ, "FINANCE_DATA_DIR": str(tmp_path), "PYTHONIOENCODING": "cp1252"})
    assert run.returncode == 0, run.stderr
    assert "Surplus -> taxable brokerage" in run.stdout.decode("cp1252") and "Fun ?" in run.stdout.decode("cp1252")


def run_budget(data: Path, *args: str, typed: str = "") -> subprocess.CompletedProcess:
    """`uv run budget.py` as you'd run it, with a data folder of the test's own and typed answers."""
    return subprocess.run([sys.executable, "budget.py", *args], cwd=Path(budget.__file__).parent, input=typed,
                          capture_output=True, text=True, encoding="utf-8", timeout=60,
                          env={**os.environ, "FINANCE_DATA_DIR": str(data), "PYTHONIOENCODING": "utf-8"})


def typed_answers(answers: dict[str, str], save: str = "") -> str:
    """What to type for the example's interview: these answers, Enter for every other question, and
    `save` for the last, whether to save."""
    prompt, asked = scripted({})
    budget.interview(budget.load(budget.BUDGET_EXAMPLE), prompt, say=lambda *_: None)
    lines = [next((answer for key, answer in answers.items() if key in question), "") for question in asked]
    assert sum(line != "" for line in lines) == len(answers)
    return "\n".join([*lines, save]) + "\n"


def test_the_interview_as_a_whole_writes_the_budget_and_offers_it_the_next_time(tmp_path):
    path = tmp_path / "budget.toml"
    none = run_budget(tmp_path)
    assert none.returncode == 1 and "No budget yet: run `uv run budget.py --interview`" in none.stderr

    first = run_budget(tmp_path, "--interview", typed=typed_answers({"Annual salary": "$123,456", "Rent, monthly": "2,150.50"}))
    assert first.returncode == 0, first.stderr
    assert "Defaults come from the made-up example." in first.stdout and f"Saved {path}." in first.stdout
    saved = budget.load(path)
    assert saved["income"]["salary"] == 123_456
    assert {line["item"]: line.get("monthly") for line in saved["line"]}["Rent"] == 2_150.5

    summary = run_budget(tmp_path)
    assert summary.returncode == 0 and summary.stdout and summary.stdout in first.stdout  # the summary it had shown

    before = path.read_bytes()
    second = run_budget(tmp_path, "--interview", typed=typed_answers({}, save="n"))
    assert second.returncode == 1 and "Defaults come from your budget.toml." in second.stdout
    assert "Annual salary, gross $ [123,456]" in second.stdout and "Not saved." in second.stdout
    assert path.read_bytes() == before


def commented_example() -> str:
    """The example budget as someone has made it their own: a comment on a line, a key the code doesn't
    know, an adjustment, and classes of its own."""
    text = budget.BUDGET_EXAMPLE.read_text(encoding="utf-8")
    text = text.replace('item = "Rent"\n', 'item = "Rent"  # the lease ends in June\nlandlord = "A. Example"\n', 1)
    assert "landlord" in text
    names = ("Necessary", "Discretionary", "Later", "Surplus")
    return (text + '\n# Trips\n[[adjustment]]\nitem = "Travel"\nmonths = [6]\nadd = 500\n'
            + "".join(f'\n[[class]]\nname = "{name}"\n' for name in names))


REWRITES = "in a way the interview can't edit in place"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_interview_keeps_an_existing_files_comments_and_keys(tmp_path, newline):
    path = tmp_path / "budget.toml"
    path.write_text(commented_example(), encoding="utf-8", newline=newline)
    start = budget.load(path)
    typed = typed_answers({"Annual salary": "123,456", "Keep these brackets": "n", "Rent, monthly": "2,150.50"}).split("\n")
    at = typed.index("n") + 1
    typed[at:at] = ["10", "20,000", "4.5", ""]  # two brackets in place of the example's
    typed[-3:-2] = ["Pet care", "Housing", "later", "60", "", ""]
    run = run_budget(tmp_path, "--interview", typed="\n".join(typed))
    assert run.returncode == 0, run.stderr
    assert REWRITES not in run.stdout and f"Saved {path}." in run.stdout
    written = path.read_bytes().decode("utf-8")
    assert written.count("\n") == written.count(newline)
    saved = budget.load(path)
    rent = next(line for line in saved["line"] if line["item"] == "Rent")
    assert (rent["monthly"], rent["landlord"]) == (2_150.5, "A. Example")
    assert saved["income"]["salary"] == 123_456
    assert saved["tax"]["federal_brackets"] == [[0, 0.1], [20_000, 0.045]]
    assert [line for line in saved["line"] if line["item"] == "Pet care"] == [
        {"group": "Housing", "item": "Pet care", "class": "Later", "monthly": 60, "category": ""}]
    assert (saved["adjustment"], saved["class"]) == (start["adjustment"], start["class"])
    comments = [line.partition("#")[2] for line in commented_example().splitlines() if "#" in line]
    assert [line.partition("#")[2] for line in written.splitlines() if "#" in line] == comments


def test_two_lines_of_one_name_each_keep_their_own_keys(tmp_path):
    lines = [*LINES[:-1], ("Food", "Dining out", "Necessary", "monthly = 90\nplace = 2"), LINES[-1]]
    text = budget_file(tmp_path, lines).read_text(encoding="utf-8")
    start = budget.load(tmp_path / "budget.toml")
    prompt, _ = scripted({"Dining out, monthly $ [90]": "95", "New line item name": "Boat"})
    plan = budget.interview(start, prompt, say=lambda *_: None)
    budget.save(plan, tmp_path / "budget.toml", budget.interview_text(text, start, plan))
    saved = [line for line in budget.load(tmp_path / "budget.toml")["line"] if line["item"] in ("Dining out", "Boat")]
    assert [(line["item"], line["monthly"], line.get("place")) for line in saved] == [
        ("Dining out", 200, None), ("Dining out", 95, 2), ("Boat", 0, None)]


def test_enter_on_every_question_leaves_the_file_byte_for_byte_the_same(tmp_path):
    """Also with Windows' line ends and byte-order mark."""
    path = tmp_path / "budget.toml"
    before = b"\xef\xbb\xbf" + budget.BUDGET_EXAMPLE.read_text(encoding="utf-8").replace("\n", "\r\n").encode()
    path.write_bytes(before)
    run = run_budget(tmp_path, "--interview", typed="\n" * 100)
    assert run.returncode == 0, run.stderr
    assert f"Nothing changed, so {path} stays as it was." in run.stdout and REWRITES not in run.stdout
    assert path.read_bytes() == before and [file.name for file in tmp_path.iterdir()] == ["budget.toml"]


@pytest.mark.parametrize("save", ["", "n"])
def test_a_file_the_interview_must_write_anew_says_so_before_the_save_question(tmp_path, save):
    """An adjustment above the lines it stands between is a layout the page can't edit either."""
    path = tmp_path / "budget.toml"
    mixed = '[[adjustment]]\nitem = "Travel"\nmonths = [6]\nadd = 500\n\n[[line]]\n'
    before = mixed.join(budget.BUDGET_EXAMPLE.read_text(encoding="utf-8").rsplit("[[line]]\n", 1))
    path.write_text(before, encoding="utf-8", newline="")
    run = run_budget(tmp_path, "--interview", typed=typed_answers({"Rent, monthly": "2,150.50"}, save=save))
    assert run.stdout.index(REWRITES) < run.stdout.index("Save to ")
    if save:
        assert run.returncode == 1 and "Not saved." in run.stdout
        assert path.read_bytes() == before.encode()
    else:
        assert run.returncode == 0, run.stderr
        saved = budget.load(path)
        assert {line["item"]: line.get("monthly") for line in saved["line"]}["Rent"] == 2_150.5
        assert saved["adjustment"] == [{"item": "Travel", "months": [6], "add": 500}]


@pytest.mark.parametrize(("typed", "kept"), [("1.45", 0.0145), ("2.9%", 0.029), ("6.2", 0.062)])
def test_a_typed_percent_is_kept_without_float_noise(typed, kept):
    assert repr(budget.parse(typed, "percent")) == repr(kept)


def test_a_brackets_rate_shows_its_decimals():
    said: list[str] = []
    budget.ask_brackets([[0, 0.045], [10_000, 0.22]], prompt=lambda _: "", say=said.append)
    assert said[1:] == ["  over $0: 4.5%", "  over $10,000: 22%"]


def test_an_interview_that_ends_early_saves_nothing(tmp_path):
    (tmp_path / "budget.toml").write_bytes(budget.BUDGET_EXAMPLE.read_bytes())
    stopped = run_budget(tmp_path, "--interview", typed="90,000\n")
    assert stopped.returncode == 1 and "Stopped; nothing saved." in stopped.stdout
    assert [path.name for path in tmp_path.iterdir()] == ["budget.toml"]
    assert (tmp_path / "budget.toml").read_bytes() == budget.BUDGET_EXAMPLE.read_bytes()


def test_an_answer_the_budget_cannot_use_is_asked_again_and_nothing_typed_is_lost(tmp_path):
    """One bad answer after another, each followed by a good one, in the program as it is run."""
    lines = typed_answers({"Annual salary": "$123,456", "HSA annual limit": "4,000", "Employer HSA contribution": "9,000",
                           "Social Security rate": "nan", "Medicare rate": "145", "Rent, monthly": "1e400"}).split("\n")
    for bad, good in {"9,000": "600", "nan": "6.2", "145": "1.45", "1e400": "2,000"}.items():
        lines.insert(lines.index(bad) + 1, good)
    run = run_budget(tmp_path, "--interview", typed="\n".join(lines))
    assert run.returncode == 0, run.stderr
    assert "It can't be more than the HSA limit, $4,000, which covers both." in run.stdout
    assert run.stdout.count("That is more than 100%.") == 1 and run.stdout.count("Type a number, like") == 2
    saved = budget.load(tmp_path / "budget.toml")
    assert (saved["income"]["salary"], saved["hsa"]["limit"], saved["hsa"]["employer"]) == (123_456, 4_000, 600)
    assert saved["tax"]["social_security_rate"] == pytest.approx(0.062)
    assert saved["tax"]["medicare_rate"] == pytest.approx(0.0145)
    assert {line["item"]: line.get("monthly") for line in saved["line"]}["Rent"] == 2_000


@pytest.mark.parametrize("answer", ["nan", "inf", "1e400", "1e30", "1,000,000,001", "-5", "ten"])
@pytest.mark.parametrize("kind", ["dollars", "percent"])
def test_what_is_not_a_usable_number_is_refused(answer, kind):
    with pytest.raises(ValueError):
        budget.parse(answer, kind)


def test_a_default_an_earlier_answer_rules_out_is_asked_again():
    plan = budget.load(budget.BUDGET_EXAMPLE)  # the employer's 500 is the default
    prompt, asked = scripted({"HSA annual limit": "400", "Employer HSA contribution": "", "Employer HSA contribution, ": "300"})
    result = budget.interview(plan, prompt, say=lambda *_: None)
    assert result["hsa"] == {"limit": 400, "employer": 300}
    assert sum("Employer HSA" in question for question in asked) == 2


def test_typed_brackets_go_up_and_their_rates_are_at_most_100_percent():
    answers = iter(["n", "110", "10", "0", "nan", "20,000", "20", "20,000", "15,000", "50,000", "2000", "30", ""])
    messages: list[str] = []
    brackets = budget.ask_brackets([[0, 0.1]], prompt=lambda _: next(answers), say=messages.append)
    assert brackets == [[0, 0.1], [20_000, 0.2], [50_000, 0.3]]
    assert sum("starts above the one before it" in message for message in messages) == 3
    assert "  Each bracket starts above the one before it, $20,000." in messages


def test_an_amount_an_adjustment_cannot_be_paid_for_with_is_asked_again(tmp_path):
    path = budget_file(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + '\n[[adjustment]]\nitem = "Rent"\nmonths = [11, 12]\nset = 2_000\n'
                    'funding = "year"\n', encoding="utf-8")
    messages: list[str] = []
    prompt, _ = scripted({"Rent, monthly": "100", "Rent, monthly ": "1,600"})
    result = budget.interview(budget.load(path), prompt, say=messages.append)
    assert {line["item"]: line.get("monthly") for line in result["line"]}["Rent"] == 1_600
    assert any("adjustment 1 (Rent)" in message and "below $0" in message for message in messages)
    budget.save(result, path)


def test_a_new_lines_name_can_not_be_one_that_is_taken():
    names = iter(["Rent", "Federal income tax", "Pet care", "Pet care", "Boat", ""])
    messages: list[str] = []
    result = budget.interview(budget.load(budget.BUDGET_EXAMPLE), say=messages.append,
                              prompt=lambda question: next(names) if question.startswith("New line item name") else "")
    items = [line["item"] for line in result["line"]]
    assert items[-3:-1] == ["Pet care", "Boat"] and len(set(items)) == len(items)
    assert [message.split(".")[0] for message in messages if "already a line" in message] == [
        f"  There is already a line called {name}" for name in ("Rent", "Federal income tax", "Pet care")]


def test_a_new_line_with_a_character_the_file_cannot_hold_is_asked_again(tmp_path):
    names, groups = iter(["Pet\x7fs", "Caf\udce9", "Boat", "Pets", ""]), iter(["", "", "Fun\x7f", "Fun"])
    messages: list[str] = []
    result = budget.interview(budget.load(budget.BUDGET_EXAMPLE), say=messages.append, prompt=lambda question: next(
        names if question.startswith("New line item name") else groups if question.startswith("  Group") else iter([""])))
    assert sum("can't be saved" in message for message in messages) == 3
    assert [line["item"] for line in result["line"]][-2] == "Pets"
    budget.save(result, tmp_path / "budget.toml")


def test_the_printed_summary_has_no_negative_zero(tmp_path, capsys):
    plan = budget.load(budget_file(tmp_path, [*LINES[:-1], ("Food", "Nothing", "Odd", "monthly = -0.001"), LINES[-1]],
                                   "".join(f'[[class]]\nname = "{name}"\n\n' for name in ("Necessary", "Discretionary", "Odd", "Surplus"))
                                   + BUDGET))
    budget.print_summary(plan)
    printed = capsys.readouterr().out
    assert "Odd" in printed and "-0.0" not in printed


def test_the_interview_and_the_example_say_the_extra_medicare_tax_is_left_out():
    prompt, asked = scripted({})
    budget.interview(budget.load(budget.BUDGET_EXAMPLE), prompt, say=lambda *_: None)
    assert any("Medicare rate, without the extra 0.9% above $200,000" in question for question in asked)
