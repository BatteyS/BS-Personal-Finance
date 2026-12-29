"""Tests for categorize.py, on synthetic rows. Nothing here is real data; the sample tests are in test_samples.py."""

from pathlib import Path

import pytest

import actions
import categorize
import config
import db
import load

NO_RULES: list[dict] = []


def database(tmp_path: Path, *rows: tuple[str, str, float, str]):
    """A fresh database holding (account, date, amount, description) rows with ids r0, r1, ..."""
    connection = db.connect(tmp_path / "finance.db")
    with connection:
        connection.executemany(
            "INSERT INTO transactions (id, account, date, amount, description, month, imported_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'test')",
            [(f"r{index}", account, day, amount, text, day[:7]) for index, (account, day, amount, text) in enumerate(rows)],
        )
    return connection


def results(connection) -> dict[str, tuple[str, str | None]]:
    """Each row's (category, transfer_id) by id."""
    return {row_id: (category, transfer_id)
            for row_id, category, transfer_id in connection.execute("SELECT id, category, transfer_id FROM transactions")}


def rules_from(tmp_path: Path, text: str) -> list[dict]:
    path = tmp_path / "rules.csv"
    path.write_text("pattern,category,match\n" + text, encoding="utf-8")
    return categorize.read_rules(path)


@pytest.mark.parametrize(("amex_day", "paired"), [("2026-10-10", True), ("2026-10-20", True), ("2026-10-09", False)])
def test_legs_pair_in_either_order_within_five_days(tmp_path, amex_day, paired):
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-15", -500.0, "AMERICAN EXPRESS DES:ACH PMT"),
        ("amex", amex_day, 500.0, "ONLINE PAYMENT - THANK YOU"),
    )
    categorize.categorize(connection, NO_RULES)
    assert (results(connection)["r0"][0] == "transfer") is paired


def test_equal_transfers_pair_one_to_one_by_closest_date(tmp_path):
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-01", -200.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("bofa_checking", "2026-10-04", -200.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("fidelity_brokerage", "2026-10-02", 200.0, "Electronic Funds Transfer Received (Cash)"),
        ("fidelity_brokerage", "2026-10-05", 200.0, "Electronic Funds Transfer Received (Cash)"),
    )
    categorize.categorize(connection, NO_RULES)
    linked = results(connection)
    assert linked["r0"] == ("transfer", "r2") and linked["r1"] == ("transfer", "r3")


def test_hints_keep_a_purchase_and_a_refund_apart(tmp_path):
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-04", -50.0, "TARGET 00012 CHICAGO IL"),
        ("amex", "2026-10-05", 50.0, "TARGET REFUND"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("uncategorized", None), "r1": ("uncategorized", None)}


@pytest.mark.parametrize("purchase", ["DEBIT CARD PURCHASE ACME RENT (Cash)", "DIRECT DEBIT ACME RENT (Cash)"])
@pytest.mark.parametrize("accounts", ["accounts.example.toml", "tests/accounts.toml"])  # hinted pairs first, and last
def test_a_purchase_from_fidelity_cash_never_pairs_with_an_equal_deposit(tmp_path, monkeypatch, accounts, purchase):
    settings = config.read_accounts(categorize.RULES_EXAMPLE.parent / accounts)
    monkeypatch.setattr(config, "ACCOUNTS", settings["accounts"])
    monkeypatch.setattr(config, "TRANSFER_PAIRS", settings["transfer_pairs"])
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-01", -500.0, purchase),
        ("bofa_checking", "2026-10-02", -500.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("fidelity_brokerage", "2026-10-03", 500.0, "Electronic Funds Transfer Received (Cash)"),
    )
    categorize.categorize(connection, rules_from(tmp_path, "RENT,housing,contains\n"))
    assert results(connection) == {"r0": ("housing", None), "r1": ("transfer", "r2"), "r2": ("transfer", "r1")}


@pytest.mark.parametrize("accounts", ["accounts.example.toml", "tests/accounts.toml"])
def test_money_passing_through_fidelity_cash_pairs_on_both_sides(tmp_path, monkeypatch, accounts):
    settings = config.read_accounts(categorize.RULES_EXAMPLE.parent / accounts)
    monkeypatch.setattr(config, "ACCOUNTS", settings["accounts"])
    monkeypatch.setattr(config, "TRANSFER_PAIRS", settings["transfer_pairs"])
    connection = database(
        tmp_path,
        ("bofa_checking", "2026-10-01", -500.0, "FID BKG SVC LLC DES:MONEYLINE"),
        ("fidelity_cash", "2026-10-02", 500.0, "Electronic Funds Transfer Received (Cash)"),
        ("fidelity_cash", "2026-10-03", -500.0, "TRANSFERRED TO VS X1-1 (Cash)"),
        ("fidelity_brokerage", "2026-10-03", 500.0, "TRANSFERRED FROM VS X1-2 (Cash)"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0"),
                                   "r2": ("transfer", "r3"), "r3": ("transfer", "r2")}


def test_a_card_paid_by_direct_debit_from_fidelity_cash_pairs_without_a_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "TRANSFER_PAIRS", [{"accounts": ("fidelity_cash", "amex"), "hints": {}}])
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-01", -80.0, "DIRECT DEBIT AMERICAN EXPRESS ACH PMT (Cash)"),
        ("amex", "2026-10-02", 80.0, "ONLINE PAYMENT - THANK YOU"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0")}


def test_a_lone_leg_falls_through_to_the_rules(tmp_path):
    connection = database(tmp_path, ("bofa_checking", "2026-10-19", -1104.0, "AMERICAN EXPRESS DES:ACH PMT"))
    categorize.categorize(connection, rules_from(tmp_path, "AMERICAN EXPRESS,shopping,contains\n"))
    assert results(connection) == {"r0": ("shopping", None)}


def test_investment_activity_is_never_spending(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_brokerage", "2026-10-30", -56.0, "REINVESTMENT FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("fidelity_brokerage", "2026-10-30", 56.0, "DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("fidelity_roth", "2026-10-16", -625.0, "YOU BOUGHT FIDELITY 500 INDEX FUND (FXAIX) (Cash)"),
        ("fidelity_401k_old", "2026-11-03", 392.0, "Change In Market Value FID FREEDOM 2065 K"),
        ("fidelity_401k_old", "2026-10-26", 3.0, "REVENUE CREDIT FID FREEDOM 2065 K"),
    )
    categorize.categorize(connection, NO_RULES)
    assert {category for category, _ in results(connection).values()} == {"investment"}


def test_employer_money_counts_for_the_hsa_but_not_the_401k(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_401k", "2026-10-15", 900.0, "Contributions AF TRGT DATE 2065 R6"),
        ("fidelity_401k", "2026-10-15", 300.0, "Contributions EMPLOYER MATCH AF TRGT DATE 2065 R6"),
        ("fidelity_hsa", "2026-10-15", 50.0, "CONTRIBUTION EMPLOYER (Cash)"),
        ("fidelity_brokerage", "2026-10-15", 75.0, "CONTRIBUTION (Cash)"),  # no cap: not a contribution
    )
    categorize.categorize(connection, NO_RULES)
    assert [category for category, _ in results(connection).values()] == [
        "retirement", "employer_match", "retirement", "uncategorized"
    ]


@pytest.mark.parametrize("source", ["fidelity_cash", "fidelity_brokerage"])
def test_a_roth_contribution_from_cash_or_a_brokerage_stays_retirement(tmp_path, source):
    connection = database(
        tmp_path,
        (source, "2026-10-15", -625.0, "TRANSFERRED TO VS X1-1 (Cash)"),
        ("fidelity_roth", "2026-10-15", 625.0, "CONTRIBUTION CURRENT YEAR (Cash)"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("retirement", "r0")}


def test_a_rollover_between_401k_plans_is_a_transfer(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_401k_old", "2026-11-03", -5326.0, "Withdrawals FID FREEDOM 2065 K"),
        ("fidelity_401k", "2026-11-04", 5326.0, "Contributions AF TRGT DATE 2065 R6"),
    )
    categorize.categorize(connection, NO_RULES)
    assert results(connection) == {"r0": ("transfer", "r1"), "r1": ("transfer", "r0")}


def test_coffee_on_the_hsa_card_is_not_a_fee(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_hsa", "2026-10-15", -5.0, "DEBIT CARD PURCHASE COFFEE SHOP (Cash)"),
        ("fidelity_cash", "2026-10-16", -20.0, "DEBIT CARD PURCHASE FEEDING AMERICA (Cash)"),
        ("fidelity_hsa", "2026-10-17", -2.0, "FEES CHARGED (Cash)"),
    )
    categorize.categorize(connection, rules_from(tmp_path, "COFFEE,dining,contains\n"))
    assert [category for category, _ in results(connection).values()] == ["dining", "uncategorized", "investment"]


def test_a_debit_card_purchase_goes_to_the_rules_whatever_its_merchant_is_called(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-15", -30.0, "DEBIT CARD PURCHASE CITY PARKING FEE (Cash)"),
        ("fidelity_hsa", "2026-10-16", -40.0, "DEBIT CARD PURCHASE MATCH PHARMACY (Cash)"),
        ("fidelity_cash", "2026-10-17", -5.0, "DEBIT CARD FEE (Cash)"),  # Fidelity's own
    )
    categorize.categorize(connection, rules_from(tmp_path, "PARKING,transit,contains\nPHARMACY,health,contains\n"))
    assert [category for category, _ in results(connection).values()] == ["transit", "health", "investment"]


def test_a_bill_by_direct_debit_goes_to_the_rules_except_on_an_account_with_a_cap(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-15", -300.0, "DIRECT DEBIT ACME HOA FEES (Cash)"),
        ("fidelity_401k", "2026-10-16", 400.0, "DIRECT DEBIT CONTRIBUTION"),
    )
    categorize.categorize(connection, rules_from(tmp_path, "HOA,housing,contains\n"))
    assert [category for category, _ in results(connection).values()] == ["housing", "retirement"]


def test_money_market_rows_in_a_fidelity_cash_account_are_investment(tmp_path):
    connection = database(
        tmp_path,
        ("fidelity_cash", "2026-10-30", 1.0, "DIVIDEND RECEIVED FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("fidelity_cash", "2026-10-30", -1.0, "REINVESTMENT FIDELITY GOVERNMENT MONEY MARKET (SPAXX) (Cash)"),
        ("bofa_checking", "2026-10-30", 1.0, "INTEREST EARNED"),  # BofA rows never take pass 1
    )
    categorize.categorize(connection, NO_RULES)
    assert [category for category, _ in results(connection).values()] == ["investment", "investment", "uncategorized"]


def test_rules_apply_top_to_bottom_and_regex_works(tmp_path):
    rules = rules_from(tmp_path, "TRADER JOE,groceries,contains\nJOE,dining,contains\n^CTA,transit,regex\n")
    connection = database(
        tmp_path,
        ("amex", "2026-10-01", -40.0, "TRADER JOE S #0007 CHICAGO IL"),
        ("amex", "2026-10-02", -18.0, "JOE'S DINER"),
        ("bofa_checking", "2026-10-03", -2.5, "cta  ventra"),
        ("bofa_checking", "2026-10-04", -2.5, "PURCHASE CTA VENTRA"),
    )
    categorize.categorize(connection, rules)
    assert [category for category, _ in results(connection).values()] == ["groceries", "dining", "transit", "uncategorized"]


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("COSTCO,snacks,contains\n", "line 2: 'snacks' isn't a category"),
        ("(unclosed,dining,regex\n", "line 2: the regex doesn't compile"),
        ("COSTCO,groceries,startswith\n", "line 2: match must be contains or regex"),
        (",groceries,contains\n", "line 2: the pattern is empty"),
    ],
)
def test_bad_rules_are_rejected_with_their_line(tmp_path, line, message):
    with pytest.raises(categorize.RulesError, match=message):
        rules_from(tmp_path, line)


def test_problems_name_the_line_of_the_file_after_a_blank_one(tmp_path):
    with pytest.raises(categorize.RulesError, match="line 5: 'snacks' isn't a category"):
        rules_from(tmp_path, "METRA,transit,contains\n\n\nCOSTCO,snacks,contains\n")
    config.SPLITS_PATH.write_text("id,line,category,amount,memo\n\n\nr0,1,snacks,-5.00,\n", encoding="utf-8")
    assert categorize.read_splits()["r0"][0]["file_line"] == 4


@pytest.mark.parametrize("cell", ["nan", "inf", "1e999"])
@pytest.mark.parametrize("name", ["min", "max"])
def test_a_min_or_max_that_is_no_finite_amount_is_refused(name, cell):
    config.RULES_PATH.write_text(f"pattern,category,match,{name}\nCOSTCO,gas,contains,{cell}\n", encoding="utf-8")
    with pytest.raises(categorize.RulesError, match=f"line 2: {name} must be an amount in dollars, not '{cell}'"):
        categorize.read_rules(config.RULES_PATH)


@pytest.mark.parametrize("header", ["Account", " max"])
def test_a_condition_column_written_another_way_is_refused_not_ignored(header):
    config.RULES_PATH.write_text(f"pattern,category,match,{header}\nCOSTCO,gas,contains,1\n", encoding="utf-8")
    with pytest.raises(categorize.RulesError, match=f"the first line has '{header}'; write it {header.strip().lower()},"):
        categorize.read_rules(config.RULES_PATH)


def test_a_quote_never_closed_in_splits_is_named_and_stops_a_save(tmp_path):
    connection = database(tmp_path, ("amex", "2026-10-04", -3.0, "CAFE"), ("amex", "2026-10-05", -5.0, "TRAIN"))
    text = 'id,line,category,amount,memo\nr0,1,dining,-3.00,"beans\nr1,1,travel,-5.00,\n'
    config.SPLITS_PATH.write_text(text, encoding="utf-8")
    [problem] = categorize.split_problems(connection)
    assert problem["reason"] == ("splits.csv, row 2: a quote opened there is never closed, "
                                 "so the rows after it can't be read")
    with pytest.raises(categorize.SplitsError, match="never closed"):
        actions.save_split("r1", [{"category": "travel", "amount": -5.0, "memo": ""}])
    assert config.SPLITS_PATH.read_text(encoding="utf-8") == text


def test_rules_and_splits_in_windows_encoding_are_refused_by_name():
    config.RULES_PATH.write_bytes("pattern,category,match\nCAFÉ,dining,contains\n".encode("cp1252"))
    with pytest.raises(categorize.RulesError, match="rules.csv isn't saved as UTF-8"):
        categorize.read_rules(config.RULES_PATH)
    config.SPLITS_PATH.write_bytes("id,line,category,amount,memo\nr0,1,dining,-5.00,CAFÉ\n".encode("cp1252"))
    with pytest.raises(categorize.SplitsError, match="splits.csv isn't saved as UTF-8"):
        categorize.read_splits()


def test_an_import_goes_on_when_rules_or_splits_are_in_windows_encoding():
    config.SPLITS_PATH.write_bytes("id,line,category,amount,memo\nr0,1,dining,-5.00,CAFÉ\n".encode("cp1252"))
    actions.rerun_rules()
    assert actions.split_lines_spent("r0") == []
    config.RULES_PATH.write_bytes("pattern,category,match\nCAFÉ,dining,contains\n".encode("cp1252"))
    [result] = actions.recategorize_after([])
    assert result["file"] == "rules.csv" and "UTF-8" in result["error"]


def test_a_rule_is_not_added_to_a_file_in_windows_encoding():
    row = {"merchant": "METRA", "pattern": "METRA", "category": "transit", "descriptions": ["METRA MOBILE"]}
    for path, add in ((config.RULES_PATH, actions.add_rules), (config.ITEM_RULES_PATH, actions.add_item_rules)):
        broken = "pattern,category,match\nCAFÉ,dining,contains\n".encode("cp1252")
        path.write_bytes(broken)
        assert f"{path.name} isn't saved as UTF-8" in add([row])["METRA"]
        assert path.read_bytes() == broken
        path.unlink()


def test_a_rule_added_to_a_file_with_windows_line_ends_keeps_one_kind(tmp_path):
    config.RULES_PATH.write_bytes(b"\xef\xbb\xbfpattern,category,match\r\nCAFE,dining,contains\r\n")
    actions.add_rule("METRA", "transit")
    assert config.RULES_PATH.read_text(encoding="utf-8") == (
        "pattern,category,match\nCAFE,dining,contains\nMETRA,transit,contains\n")
    assert b"\r\r" not in config.RULES_PATH.read_bytes()


def test_a_new_rule_recategorizes_everything(tmp_path):
    connection = database(tmp_path, ("amex", "2026-09-01", -12.0, "METRA MOBILE"), ("amex", "2026-10-01", -12.0, "METRA MOBILE"))
    categorize.categorize(connection, NO_RULES)
    assert {category for category, _ in results(connection).values()} == {"uncategorized"}
    categorize.categorize(connection, rules_from(tmp_path, "METRA,transit,contains\n"))
    assert {category for category, _ in results(connection).values()} == {"transit"}


@pytest.mark.parametrize(
    ("description", "key"),
    [
        ("COSTCO WHSE #0123 CHICAGO IL", "COSTCO WHSE CHICAGO IL"),
        ("7-ELEVEN 00036 00037CHICAGO IL", "ELEVEN CHICAGO IL"),
        ("VENMO DES:PAYMENT ID:0000000000011 INDN:REDACTED CO ID:0000000012 WEB",
         "VENMO DES:PAYMENT ID INDN:REDACTED CO ID WEB"),
    ],
)
def test_merchant_keys_drop_store_numbers(description, key):
    assert categorize.merchant_key(description) == key


def test_the_report_groups_uncategorized_rows_largest_first(tmp_path):
    connection = database(
        tmp_path,
        ("amex", "2026-10-01", -4.0, "7-ELEVEN 00036 CHICAGO IL"),
        ("amex", "2026-10-08", -5.0, "7-ELEVEN 00041 CHICAGO IL"),
        ("amex", "2026-10-09", -82.0, "ANTHROPIC SAN FRANCISCO CA"),
        ("amex", "2026-09-09", -82.0, "ANTHROPIC SAN FRANCISCO CA"),
    )
    categorize.categorize(connection, NO_RULES)
    report = categorize.uncategorized_report(connection, "2026-10")
    assert [(group["merchant"], group["count"], group["total"], group["pattern"]) for group in report] == [
        ("ANTHROPIC SAN FRANCISCO CA", 1, -82.0, "ANTHROPIC SAN FRANCISCO CA"),
        ("ELEVEN CHICAGO IL", 2, -9.0, "7-ELEVEN"),
    ]


@pytest.mark.parametrize(
    ("descriptions", "pattern"),
    [
        (["COSTCO WHSE #0123 CHICAGO IL"], "COSTCO WHSE"),
        (["7-ELEVEN 00036 CHICAGO IL", "7-ELEVEN 00041 CHICAGO IL"], "7-ELEVEN"),
        (["TST* POTBELLY - 0123 CHICAGO IL"], "TST* POTBELLY"),
        (["SQ *BLUE CAFE  Chicago", "SQ *BLUE CAFE EVANSTON"], "SQ *BLUE CAFE"),
        (["00036 METRA MOBILE", "00041 METRA MOBILE"], "MOBILE"),  # no leading word in common
        # Never a payment app's prefix alone: it would take every purchase paid that way.
        (["APLPAY 7-ELEVEN 00036 CHICAGO IL"], "APLPAY 7-ELEVEN"),
        (["TST* 1234 CAFE"], "TST* 1234 CAFE"),
        (["SQ *76 10012345 CHICAGO IL"], "SQ *76"),
        (["PAYPAL *4U STORE 0123"], "PAYPAL *4U STORE"),
        (["TST* 1234 CAFE", "TST* 1235 CAFE"], "CAFE"),
        (["TST* 1234 BLUE CAFE CHICAGO IL", "TST* 1235 BLUE CAFE CHICAGO IL"], "BLUE CAFE CHICAGO IL"),
        (["0036 PAYPAL ZED", "0041 PAYPAL ZED"], "ZED"),
        # Nor Fidelity's words for every debit card purchase.
        (["DEBIT CARD PURCHASE 7-ELEVEN 00036 CHICAGO IL"], "7-ELEVEN"),
        (["DEBIT CARD PURCHASE BLUE CAFE 12", "DEBIT CARD PURCHASE BLUE CAFE 13"], "BLUE CAFE"),
        (["DEBIT CARD PURCHASE"], "DEBIT CARD PURCHASE"),
        (["CHECKCARD 1004 TRADER JOE S #0123 CHICAGO IL"], "TRADER JOE S"),
        (["CHECKCARD 1004 BLUE CAFE 12", "CHECKCARD 1009 BLUE CAFE 13"], "BLUE CAFE"),
    ],
)
def test_the_suggested_pattern_matches_every_row_it_came_from(descriptions, pattern):
    suggestion = categorize.suggested_pattern(descriptions)
    assert suggestion == pattern
    assert all(suggestion in load.normalize(description) for description in descriptions)


def test_a_rule_on_the_banks_card_word_is_not_offered_for_another_merchant():
    group = {"merchant": categorize.merchant_key("CHECKCARD 1009 BLUE CAFE IL")}
    rules = [{"pattern": "CHECKCARD", "category": "groceries", "match": "contains"}]
    assert categorize.suggest_category(group, rules, {}, {"groceries"}) == ("", "")


def test_the_suggested_pattern_is_text_from_a_description_when_digits_sit_inside_the_words():
    assert categorize.suggested_pattern(["A12B34C", "A56B78C"]) == "A12B34C"
    # "IL" is in both, but a rule on so short a word would take other merchants' rows too.
    assert categorize.suggested_pattern(["SHOP12NOW IL", "SHOP34NOW IL"]) == "SHOP12NOW IL"


def test_the_rules_file_starts_from_the_example(tmp_path):
    path = categorize.ensure_rules_file(tmp_path / "data" / "rules.csv")
    assert path.read_text(encoding="utf-8") == categorize.RULES_EXAMPLE.read_text(encoding="utf-8")
    assert [rule["category"] for rule in categorize.read_rules(path)][:2] == ["groceries", "groceries"]


@pytest.mark.parametrize(("description", "category"), [
    ("RENT PAYMENT", "housing"),
    ("ACME RENT", "housing"),
    ("Acme Rent #12", "housing"),
    ("CHARITABLE CONTRIBUTION", "uncategorized"),  # a gift, not retirement saving
    ("PARENT TEACHER SHOP", "uncategorized"),
    ("CAR RENTAL", "uncategorized"),
])
def test_the_examples_rent_rule_matches_the_word_only(description, category):
    assert categorize.rule_category(description, categorize.read_rules(categorize.RULES_EXAMPLE)) == category


def test_a_contribution_to_a_capped_account_needs_no_example_rule(tmp_path):
    connection = database(tmp_path, ("fidelity_roth", "2026-10-15", 625.0, "CONTRIBUTION CURRENT YEAR (Cash)"),
                          ("bofa_checking", "2026-10-16", -50.0, "FOOD PANTRY CONTRIBUTION"))
    categorize.categorize(connection, categorize.read_rules(categorize.RULES_EXAMPLE))
    assert [category for category, _ in results(connection).values()] == ["retirement", "uncategorized"]


def test_going_out_is_a_spending_category_rules_can_use(tmp_path):
    rules = rules_from(tmp_path, "KINGS HEAD PUB,Going Out,contains\n")
    assert rules[0]["category"] == "going out"
    assert categorize.rule_category("KINGS HEAD PUB CHICAGO IL", rules) == "going out"
    assert "going out" in categorize.config.SPENDING_CATEGORIES
