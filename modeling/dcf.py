import numpy as np
import pandas as pd
from .data import fetch_market_risk_premium, fetch_forex_data, fetch_forex_akshare
from .constants import MARGINAL_TAX_RATE, TERMINAL_RISK_PREMIUM, RISK_FREE_RATE_US, RISK_FREE_RATE_CHINA, RISK_FREE_RATE_INTERNATIONAL, CHINA_MARKET_RISK_PREMIUM
from . import style as S

def get_risk_free_rate(country):
    """
    根据国家返回无风险利率。
    港股归入中国体系，使用中国无风险利率。
    """
    if country in ['United States', 'US']:
        return RISK_FREE_RATE_US
    elif country in ['China', 'CN', 'Hong Kong', 'HK']:
        return RISK_FREE_RATE_CHINA
    else:
        return RISK_FREE_RATE_INTERNATIONAL

def calculate_wacc(base_year_data, company_profile, apikey, verbose=True, forex_rate=None):
    """Calculate WACC.

    Parameters
    ----------
    forex_rate : float, optional
        Pre-fetched exchange rate from company_currency to reporting_currency.
        If provided, skips all forex API calls (avoids redundant network requests).
    """
    country_mapping = {'CN': 'China', 'US': 'United States', 'HK': 'Hong Kong'}
    country = company_profile.get('country', 'United States')
    mapped_country = country_mapping.get(country, country)

    # For A-shares (China) and HK stocks, skip FMP API calls for market risk premium
    # HK归入中国体系：同一风险溢价，同一无风险利率，仅多汇率处理
    if mapped_country in ('China', 'Hong Kong'):
        total_equity_risk_premium = CHINA_MARKET_RISK_PREMIUM
        # HK stocks may need forex (e.g. CNY reporting + HKD trading)
        if mapped_country == 'Hong Kong':
            reporting_currency = base_year_data.get('Reported Currency', 'HKD')
            company_currency = company_profile.get('currency', 'HKD')
            if not forex_rate and company_currency != reporting_currency and apikey:
                forex_data = fetch_forex_data(apikey)
            else:
                forex_data = {}
        else:
            forex_data = {}
    else:
        # Only fetch forex if no pre-fetched rate and currencies might differ
        same_currency = base_year_data.get('Reported Currency', 'USD') == company_profile.get('currency', 'USD')
        forex_data = {} if forex_rate or same_currency else fetch_forex_data(apikey)
        market_risk_premium_data = fetch_market_risk_premium(apikey)
        total_equity_risk_premium = market_risk_premium_data.get(mapped_country, 5.0) / 100

    # Summary stores values in millions; convert market_cap to same scale
    total_debt = float(base_year_data.get('(+) Total Debt', 0))
    market_cap = float(company_profile.get('marketCap', 0)) / 1_000_000
    reporting_currency = base_year_data.get('Reported Currency', 'USD')
    company_currency = company_profile.get('currency', 'USD')

    if company_currency != reporting_currency:
        if forex_rate:
            # Use pre-fetched rate: forex_rate = 1 reporting_currency → ? company_currency
            # WACC needs company_currency → reporting_currency (inverse direction)
            exchange_rate = 1.0 / forex_rate
        else:
            forex_key = f"{company_currency}/{reporting_currency}"
            exchange_rate = forex_data.get(forex_key)
            if not exchange_rate:
                exchange_rate = fetch_forex_akshare(company_currency, reporting_currency) or 1.0
        market_cap = market_cap * exchange_rate

    beta = float(company_profile.get('beta', 1.0))
    cost_of_debt = float(base_year_data.get('Cost of Debt (%)', 0)) / 100

    market_cap_missing = pd.isna(market_cap) or market_cap <= 0
    if market_cap_missing:
        # Quote fetch failed upstream (price/market cap unknown). Fall back to
        # an all-equity structure: weighting equity at 0 would yield WACC≈0 and
        # nonsense terminal values downstream.
        if verbose:
            print("Warning: Market Cap is NaN or 0. Falling back to 100% equity weighting.")
        debt_weighting = 0.0
        equity_weighting = 1.0
    else:
        if pd.isna(total_debt) or total_debt < 0:
            if verbose:
                print("Warning: Total Debt is NaN. Setting Debt Weighting to 0.")
            total_debt = 0.0
        total_capital = total_debt + market_cap
        debt_weighting = total_debt / total_capital
        equity_weighting = market_cap / total_capital

    risk_free_rate = get_risk_free_rate(company_profile.get('country', 'United States'))
    cost_of_equity = risk_free_rate + total_equity_risk_premium * beta
    wacc = cost_of_debt * (1 - MARGINAL_TAX_RATE) * debt_weighting + cost_of_equity * equity_weighting

    wacc_details = [
        ("Risk-free rate", f"{risk_free_rate:.1%}"),
        ("Total equity risk premium", f"{total_equity_risk_premium:.1%}"),
        ("Beta", f"{beta:.1f}"),
        ("Cost of debt", f"{cost_of_debt:.1%}"),
        ("Marginal tax rate", f"{MARGINAL_TAX_RATE:.0%}"),
        ("Debt weighting", f"{debt_weighting:.1%}"),
        ("Equity weighting", f"{equity_weighting:.1%}"),
        ("Calculated WACC", f"{wacc:.1%}")
    ]
    if market_cap_missing:
        wacc_details.insert(-1, ("Note", "Market cap unavailable — assumed all-equity"))

    if verbose:
        print_wacc_details(wacc_details)

    return wacc, total_equity_risk_premium, wacc_details


def print_wacc_details(wacc_details):
    print(f"\n{S.subheader('WACC Calculation Parameters')}")
    max_label_length = max(len(lbl) for lbl, _ in wacc_details)
    max_value_length = max(len(val) for _, val in wacc_details)
    for lbl, val in wacc_details:
        is_result = lbl.startswith('Calculated')
        lbl_str = f"  {S.label(lbl.ljust(max_label_length))}" if is_result else f"  {lbl.ljust(max_label_length)}"
        val_str = S.value(val.rjust(max_value_length)) if is_result else val.rjust(max_value_length)
        print(f"{lbl_str} : {val_str}")

def calculate_dcf(base_year_data, valuation_params, financial_data, company_info, company_profile,
                  *, include_table=True):
    """Use one set of cash flows for displayed forecasts and price-only scenarios."""
    base_year = valuation_params['base_year']
    forecast_year_1 = valuation_params.get('forecast_year_1', base_year + 1)
    fy_end_month = valuation_params.get('fy_end_month', 12)
    base_year_label = f'FY{base_year}' if fy_end_month != 12 else str(base_year)
    revenue = float(base_year_data['Revenue'])
    ebit = float(base_year_data['EBIT'])
    tax_rate = float(base_year_data['Average Tax Rate'])
    invested_capital = float(base_year_data['Invested Capital'])
    cash = float(base_year_data['(-) Cash & Equivalents'])
    total_investments = float(base_year_data['(-) Total Investments'])
    total_debt = float(base_year_data['(+) Total Debt'])
    minority_interest = float(base_year_data['Minority Interest'])
    outstanding_shares = float(base_year_data['Outstanding Shares'])
    reported_currency = base_year_data.get('Reported Currency')
    revenue_growth_rate_base_year = float(base_year_data['Revenue Growth (%)']) / 100
    reinvestments_base_year = float(base_year_data['Total Reinvestment'])
 
    revenue_growth_1 = valuation_params['revenue_growth_1'] / 100
    revenue_growth_2 = valuation_params['revenue_growth_2'] / 100
    ebit_margin = valuation_params['ebit_margin'] / 100
    convergence = valuation_params['convergence']
    revenue_invested_capital_ratio_1 = valuation_params['revenue_invested_capital_ratio_1']
    revenue_invested_capital_ratio_2 = valuation_params['revenue_invested_capital_ratio_2']
    revenue_invested_capital_ratio_3 = valuation_params['revenue_invested_capital_ratio_3']
    tax_rate = valuation_params['tax_rate'] / 100
    wacc = valuation_params['wacc'] / 100
    terminal_wacc = get_risk_free_rate(company_profile.get('country', 'United States')) + TERMINAL_RISK_PREMIUM
    ronic = valuation_params['ronic']
    risk_free_rate = valuation_params['risk_free_rate']

    base_ebit_margin = ebit / revenue
    prev_revenue = revenue
    discounted = []
    rows = []
    if include_table:
        base_fcff = ebit * (1 - tax_rate) - reinvestments_base_year
        rows.append([
            base_year_label, revenue_growth_rate_base_year, revenue, base_ebit_margin, ebit, tax_rate,
            ebit * (1 - tax_rate), reinvestments_base_year, base_fcff, wacc, 1, base_fcff
        ])

    for year in range(1, 12):
        if year == 1:
            revenue_growth = revenue_growth_1
        elif year <= 5:
            revenue_growth = revenue_growth_2
        elif year <= 10:
            revenue_growth = revenue_growth_2 + (risk_free_rate - revenue_growth_2) * (year - 5) / 5
        else:
            revenue_growth = risk_free_rate

        if year <= convergence:
            ebit_margin_current = base_ebit_margin + (ebit_margin - base_ebit_margin) * year / convergence
        else:
            ebit_margin_current = ebit_margin

        revenue_current = prev_revenue * (1 + revenue_growth)
        ebit_current = revenue_current * ebit_margin_current
        tax_to_ebit = tax_rate
        ebit_after_tax = ebit_current * (1 - tax_to_ebit)
 
        if year == 1:
            if revenue_current > prev_revenue:
                reinvestments = (revenue_current - prev_revenue) / revenue_invested_capital_ratio_1 if revenue_invested_capital_ratio_1 != 0 else 0
            else:
                reinvestments = 0
        elif year <= 2:
            reinvestments = (revenue_current - prev_revenue) / revenue_invested_capital_ratio_1 if revenue_invested_capital_ratio_1 != 0 else 0
        elif year <= 5:
            reinvestments = (revenue_current - prev_revenue) / revenue_invested_capital_ratio_2 if revenue_invested_capital_ratio_2 != 0 else 0
        elif year <= 10:
            reinvestments = (revenue_current - prev_revenue) / revenue_invested_capital_ratio_3 if revenue_invested_capital_ratio_3 != 0 else 0
        else:
            reinvestments = (risk_free_rate / ronic) * ebit_after_tax       

        fcff = ebit_after_tax - reinvestments

        if year <= 5:
            wacc_current = wacc
        elif year <= 10:
            wacc_current = wacc + (terminal_wacc - wacc) * (year - 5) / 5
        else:
            wacc_current = terminal_wacc

        discount_factor = 1 / (1 + wacc_current) ** year if year <= 10 else None
        pv_fcff = fcff * discount_factor if year <= 10 else None
        if year <= 10:
            discounted.append(pv_fcff)
        if include_table:
            rows.append([
                forecast_year_1 + year - 1, revenue_growth, revenue_current, ebit_margin_current,
                ebit_current, tax_to_ebit, ebit_after_tax, reinvestments, fcff, wacc_current,
                discount_factor, pv_fcff
            ])
        prev_revenue = revenue_current

    dcf_table = None
    if include_table:
        dcf_table = pd.DataFrame(rows, columns=[
            'Year', 'Revenue Growth Rate', 'Revenue', 'EBIT Margin', 'EBIT', 'Tax to EBIT',
            'EBIT(1-t)', 'Reinvestments', 'FCFF', 'WACC', 'Discount Factor', 'PV (FCFF)'
        ])
    terminal_fcff = fcff
    terminal_value = terminal_fcff / (terminal_wacc - risk_free_rate)
    pv_terminal_value = terminal_value / (1 + terminal_wacc) ** 10

    pv_cf_next_10_years = np.sum(discounted)
    enterprise_value = pv_cf_next_10_years + pv_terminal_value + cash + total_investments

    equity_value = enterprise_value - total_debt - minority_interest
    if outstanding_shares > 0:
        price_per_share = (equity_value * 1_000_000) / outstanding_shares
    else:
        price_per_share = 0

    results = {
        'dcf_table': dcf_table,
        'pv_cf_next_10_years': pv_cf_next_10_years,
        'pv_terminal_value': pv_terminal_value,
        'enterprise_value': enterprise_value,
        'equity_value': equity_value,
        'price_per_share': price_per_share,
        'cash': cash,
        'total_investments': total_investments,
        'total_debt': total_debt,
        'minority_interest': minority_interest,
        'outstanding_shares': outstanding_shares,
        'reported_currency': reported_currency
    }

    return results

def reverse_dcf(base_year_data, valuation_params, financial_data, company_info, company_profile, market_price, forex_rate=None):
    """Given a market price, solve for implied revenue growth AND implied EBIT margin.

    Solves two independent problems:
    1. Fix EBIT margin at user's assumption → solve for implied revenue growth
    2. Fix revenue growth at user's assumption → solve for implied EBIT margin

    Returns dict with both implied values and convergence status.
    """
    from scipy.optimize import brentq

    # Convert market price to reporting currency if needed
    target_price = market_price
    if forex_rate and forex_rate != 1:
        target_price = market_price / forex_rate

    def _solve(variable, lo, hi):
        """Solve for one variable. Returns (value, converged)."""
        def _diff(val):
            params = valuation_params.copy()
            if variable == 'growth':
                params['revenue_growth_2'] = val
                params['revenue_growth_1'] = min(val * 1.5, val + 10)
            elif variable == 'margin':
                params['ebit_margin'] = val
            try:
                result = calculate_dcf(base_year_data, params, financial_data, company_info, company_profile, include_table=False)
                return result['price_per_share'] - target_price
            except Exception:
                return float('inf')

        try:
            implied = brentq(_diff, lo, hi, xtol=0.01, maxiter=100)
            return round(implied, 2), True
        except ValueError:
            return None, False

    # Solve for implied revenue growth (holding margin fixed)
    implied_growth, growth_converged = _solve('growth', -30, 60)

    # Solve for implied EBIT margin (holding growth fixed)
    implied_margin, margin_converged = _solve('margin', -20, 70)

    return {
        "implied_growth_rate": implied_growth,
        "growth_converged": growth_converged,
        "your_growth": valuation_params['revenue_growth_2'],
        "implied_ebit_margin": implied_margin,
        "margin_converged": margin_converged,
        "your_margin": valuation_params['ebit_margin'],
    }


def sensitivity_analysis(base_year_data, valuation_params, financial_data, company_info, company_profile):
    revenue_growth_2_range = [valuation_params['revenue_growth_2'] + i for i in range(-5, 6)]
    ebit_margin_range = [valuation_params['ebit_margin'] + i for i in range(-5, 6)]

    values = []

    for revenue_growth_2 in revenue_growth_2_range:
        row = []
        for ebit_margin in ebit_margin_range:
            updated_params = valuation_params.copy()
            updated_params['revenue_growth_2'] = revenue_growth_2
            updated_params['ebit_margin'] = ebit_margin

            results = calculate_dcf(base_year_data, updated_params, financial_data, company_info, company_profile, include_table=False)
            row.append(results['price_per_share'])
        values.append(row)

    return pd.DataFrame(values, index=revenue_growth_2_range, columns=ebit_margin_range)


def print_sensitivity_table(table, valuation_params, forex_rate=None, stock_currency=None, reported_currency=None):
    """Print revenue growth vs EBIT margin sensitivity table with highlighting.

    If forex_rate is provided and currencies differ, values are converted to stock trading currency.
    """
    base_growth = valuation_params['revenue_growth_2']
    base_margin = valuation_params['ebit_margin']

    # Determine if currency conversion is needed
    need_convert = (forex_rate and stock_currency and reported_currency
                    and reported_currency != stock_currency)

    # Column header (EBIT Margin label + values)
    col_width = 10
    row_label_width = 8
    margin_label = f"{S.DIM}{'EBIT ▸':>{row_label_width}}{S.RESET}  "
    header = margin_label
    for col in table.columns:
        col_str = f"{int(col)}%"
        if col == base_margin:
            header += f"{S.BOLD}{S.BRIGHT_CYAN}{col_str:>{col_width}}{S.RESET}"
        else:
            header += f"{col_str:>{col_width}}"
    print(header)
    # Separator
    print(f"{S.DIM}{'Growth ▾':>{row_label_width}}{S.RESET}  {'─' * (col_width * len(table.columns))}")

    # Data rows
    for idx in table.index:
        # Row label
        row_label = f"{int(idx)}%"
        if idx == base_growth:
            row_str = f"{S.BOLD}{S.BRIGHT_CYAN}{row_label:>{row_label_width}}{S.RESET} |"
        else:
            row_str = f"{row_label:>{row_label_width}} |"

        for col in table.columns:
            val = table.loc[idx, col]
            if need_convert:
                val = val * forex_rate
            formatted = f"{val:,.0f}"
            if idx == base_growth and col == base_margin:
                row_str += f"{S.BOLD}{S.BRIGHT_GREEN}{formatted:>{col_width}}{S.RESET}"
            elif idx == base_growth or col == base_margin:
                row_str += f"{S.BRIGHT_CYAN}{formatted:>{col_width}}{S.RESET}"
            else:
                row_str += f"{formatted:>{col_width}}"
        print(row_str)


def wacc_sensitivity_analysis(base_year_data, valuation_params, financial_data, company_info, company_profile):
    """Sensitivity analysis: price per share vs WACC."""
    wacc_base = valuation_params['wacc']
    # Round base to 1 decimal so it matches a wacc_range entry (which are all round(..., 1))
    wacc_base_rounded = round(wacc_base, 1)
    wacc_range = [round(wacc_base_rounded + i * 0.5, 1) for i in range(-5, 6)]

    results_list = {}
    for wacc_val in wacc_range:
        updated_params = valuation_params.copy()
        updated_params['wacc'] = wacc_val
        result = calculate_dcf(base_year_data, updated_params, financial_data, company_info, company_profile, include_table=False)
        results_list[wacc_val] = result['price_per_share']

    return results_list, wacc_base_rounded


def print_wacc_sensitivity(results_list, wacc_base, forex_rate=None, stock_currency=None, reported_currency=None):
    """Print WACC sensitivity table with highlighting.

    If forex_rate is provided and currencies differ, values are converted to stock trading currency.
    """
    # Determine if currency conversion is needed
    need_convert = (forex_rate and stock_currency and reported_currency
                    and reported_currency != stock_currency)

    col_width = 12
    # Header row
    header = ' ' * 4
    for wacc_val in results_list:
        wacc_str = f"{wacc_val:.1f}%"
        if wacc_val == wacc_base:
            header += f"{S.BOLD}{S.BRIGHT_CYAN}{wacc_str:>{col_width}}{S.RESET}"
        else:
            header += f"{wacc_str:>{col_width}}"
    print(header)

    # Value row
    row_str = '    '
    for wacc_val, price in results_list.items():
        display_price = price * forex_rate if need_convert else price
        formatted = f"{display_price:,.0f}"
        if wacc_val == wacc_base:
            row_str += f"{S.BOLD}{S.BRIGHT_GREEN}{formatted:>{col_width}}{S.RESET}"
        else:
            row_str += f"{formatted:>{col_width}}"
    print(row_str)


def print_dcf_results(results, company_name, ttm_quarter='', ttm_label='', forex_rate=None, stock_currency=None):
    dcf_table = results['dcf_table']
    print(f"\n{S.header(f'{company_name} Free Cashflow Forecast Results - 10 years, in millions')}")

    formatted_dcf_table = dcf_table.copy()
    for col in formatted_dcf_table.columns:
        if col in ['Year']:
            formatted_dcf_table[col] = formatted_dcf_table[col].apply(lambda x: str(x) if isinstance(x, str) else f"{int(x)}")
        elif col in ['Revenue Growth Rate', 'EBIT Margin', 'Tax to EBIT', 'WACC']:
            formatted_dcf_table[col] = formatted_dcf_table[col].apply(lambda x: f"{x:.1%}" if pd.notnull(x) else 'N/A')
        elif col in ['Discount Factor']:
            formatted_dcf_table[col] = formatted_dcf_table[col].apply(lambda x: f"{x:.3f}" if pd.notnull(x) else 'N/A')
        elif col in ['Revenue', 'EBIT', 'EBIT(1-t)', 'Reinvestments', 'FCFF', 'PV (FCFF)']:
            formatted_dcf_table[col] = formatted_dcf_table[col].apply(lambda x: f"{x:,.0f}" if pd.notnull(x) else 'N/A')

    # ttm_label: e.g. '2026Q1 TTM'; ttm_quarter: legacy fallback e.g. 'Q1'
    if ttm_label:
        base_label = f'Base ({ttm_label})'
    elif ttm_quarter:
        base_label = f'Base ({ttm_quarter} LTM)'
    else:
        base_label = 'Base Year'
    formatted_dcf_table.index = [base_label] + list(range(1, 11)) + ['Terminal Year']

    # Rename for display: EBIT → Operating Profit (EBIT)
    formatted_dcf_table = formatted_dcf_table.rename(columns={'EBIT': 'Operating Profit (EBIT)'})

    print(formatted_dcf_table.T.to_string())

    print(f"\n{S.subheader('Valuation Calculation - in millions')}")
    valuation_calculation = [
        ("PV (FCFF over next 10 years)", results['pv_cf_next_10_years']),
        ("PV (Terminal value)", results['pv_terminal_value']),
        ("Sum of PV", results['pv_cf_next_10_years'] + results['pv_terminal_value']),
        ("+ Cash & Cash Equivalents", results['cash']),
        ("+ Total Investments", results['total_investments']),
        ("Enterprise Value", results['enterprise_value']),
        ("- Total Debt", results['total_debt']),
        ("- Minority Interest", results['minority_interest']),
        ("Equity Value", results['equity_value']),
        ("Outstanding Shares", results['outstanding_shares']),
        (f"Equity Price per Share ({results['reported_currency']})" if results['reported_currency'] else "Equity Price per Share", results['price_per_share'])
    ]

    # If reporting currency differs from stock trading currency, add a converted price line
    converted_price = None
    if forex_rate and stock_currency and results.get('reported_currency') and results['reported_currency'] != stock_currency:
        converted_price = results['price_per_share'] * forex_rate
        valuation_calculation.append(
            (f"Equity Price per Share ({stock_currency})", converted_price)
        )

    max_label_length = max(len(label) for label, _ in valuation_calculation)
    max_value_length = max(len(f"{value:,.0f}") if isinstance(value, (int, float)) else len(str(value)) for _, value in valuation_calculation)

    for lbl, val in valuation_calculation:
        if lbl.startswith("Equity Price per Share"):
            formatted_value = f"{val:,.2f}"
            # Show forex conversion note for the converted currency line
            if converted_price is not None and stock_currency and lbl.endswith(f"({stock_currency})"):
                forex_note = f"  {S.DIM}(× {forex_rate:.4f}){S.RESET}"
                print(f"\n{S.label(lbl.ljust(max_label_length))} : {S.BOLD}{S.BRIGHT_GREEN}{formatted_value.rjust(max_value_length)}{S.RESET}{forex_note}")
            else:
                print(f"\n{S.label(lbl.ljust(max_label_length))} : {S.BOLD}{S.BRIGHT_GREEN}{formatted_value.rjust(max_value_length)}{S.RESET}")
        elif lbl == 'Equity Value':
            formatted_value = f"{val:,.0f}" if isinstance(val, (int, float)) else str(val)
            print(f"  {S.label(lbl.ljust(max_label_length))} : {S.value(formatted_value.rjust(max_value_length))}")
        else:
            formatted_value = f"{val:,.0f}" if isinstance(val, (int, float)) else str(val)
            print(f"  {lbl.ljust(max_label_length)} : {formatted_value.rjust(max_value_length)}")


# ── Buffett Owner Earnings Valuation ──────────────────────────────────

def calculate_buffett(summary_df, company_profile, outstanding_shares, forex_rate=None):
    """Buffett-style Owner Earnings valuation.

    Owner Earnings = Net Income + D&A - Maintenance CapEx - ΔWorking Capital
    Approximation: Maintenance CapEx ≈ D&A → Owner Earnings ≈ Net Income - ΔWC

    For A-shares: uses 扣非归母净利润 (Deducted NI) if available.
    Growth = avg_ROE × (1 - recent_payout), capped at [0%, rf+8%].
    ΔWC uses historical average across available years.
    Terminal growth = 3%.
    Discount rate = max(10%, rf + 5%).
    """
    import numpy as np

    country = company_profile.get('country', 'United States')
    country_map = {'CN': 'China', 'US': 'United States', 'HK': 'Hong Kong'}
    mapped = country_map.get(country, country)
    rf = get_risk_free_rate(mapped)

    n_cols = len(summary_df.columns)

    # ── Helper: extract value from summary_df ──
    def _val(row_name, col=0):
        if row_name in summary_df.index:
            v = pd.to_numeric(summary_df.loc[row_name].iloc[col], errors='coerce')
            return float(v) if pd.notnull(v) else 0.0
        return 0.0

    def _vals(row_name):
        """Get all non-NaN values for a row across years."""
        if row_name not in summary_df.index:
            return []
        result = []
        for i in range(n_cols):
            v = pd.to_numeric(summary_df.loc[row_name].iloc[i], errors='coerce')
            if pd.notnull(v):
                result.append(float(v))
        return result

    # ── Net Income: use Deducted NI for A-shares if available ──
    deducted_ni = _val('_Deducted NI')
    regular_ni = _val('Net Income')
    is_a_share = country in ('CN', 'China')
    if is_a_share and deducted_ni != 0:
        net_income = deducted_ni
        ni_label = '扣非归母净利润'
    else:
        net_income = regular_ni
        ni_label = '归母净利润'

    # ── Base year data ──
    da = _val('(-) D&A')
    wc = _val('(+) ΔWorking Capital')
    cash = _val('(-) Cash & Equivalents')
    total_investments = _val('(-) Total Investments')
    total_debt = _val('(+) Total Debt')
    minority = _val('Minority Interest')
    reported_currency = summary_df.loc['Reported Currency'].iloc[0] if 'Reported Currency' in summary_df.index else 'USD'

    # ── Owner Earnings (base year) ──
    maintenance_capex = da
    owner_earnings = net_income + da - maintenance_capex - wc  # = net_income - wc

    if owner_earnings <= 0:
        return {
            'available': False,
            'reason': 'Owner Earnings ≤ 0 (company not generating positive owner earnings)',
            'owner_earnings': owner_earnings,
        }

    # ── Historical average ROE ──
    roe_vals = _vals('ROE (%)')
    roe_vals_positive = [r for r in roe_vals if r > 0]
    avg_roe = np.mean(roe_vals_positive) if roe_vals_positive else 0
    base_roe = _val('ROE (%)')

    # ── Historical average ΔWC ──
    wc_vals = _vals('(+) ΔWorking Capital')
    avg_wc = np.mean(wc_vals) if wc_vals else wc

    # ── Recent Payout Ratio (most recent available, look back up to 1 year) ──
    payout = 0
    payout_year_offset = None
    if 'Payout Ratio (%)' in summary_df.index:
        for i in range(min(2, n_cols)):  # check col 0 (most recent) then col 1
            v = pd.to_numeric(summary_df.loc['Payout Ratio (%)'].iloc[i], errors='coerce')
            if pd.notnull(v) and v > 0:
                payout = float(v)
                payout_year_offset = i
                break

    # ── Discount rate: Buffett's hurdle rate ──
    discount_rate = max(0.10, rf + 0.05)

    # ── Growth rate: avg_ROE × (1 - payout) ──
    # Cap payout at 100%: payout > 100% means paying from reserves, retention floor = 0
    payout = min(payout, 100.0)
    retention = 1 - (payout / 100) if payout > 0 else 0.7
    if avg_roe > 0:
        sustainable_growth = (avg_roe / 100) * retention
    else:
        sustainable_growth = rf

    growth_phase1 = min(sustainable_growth, rf + 0.08)
    growth_phase1 = max(growth_phase1, 0)

    terminal_growth = 0.03  # 3% perpetual growth

    # ── Owner Earnings using historical avg ΔWC ──
    owner_earnings_avg = net_income - avg_wc

    if owner_earnings_avg <= 0:
        # Fall back to base year OE if avg-based is negative
        owner_earnings_avg = owner_earnings

    # ── 10-year DCF ──
    pv_total = 0
    oe = owner_earnings_avg
    projection_table = []

    for yr in range(1, 11):
        if yr <= 5:
            g = growth_phase1
        else:
            g = growth_phase1 + (terminal_growth - growth_phase1) * (yr - 5) / 5
        oe = oe * (1 + g)
        pv = oe / (1 + discount_rate) ** yr
        pv_total += pv
        projection_table.append({
            'year': yr, 'growth': g, 'owner_earnings': oe, 'pv': pv
        })

    # Terminal value
    terminal_oe = oe * (1 + terminal_growth)
    terminal_value = terminal_oe / (discount_rate - terminal_growth)
    pv_terminal = terminal_value / (1 + discount_rate) ** 10

    # ── Intrinsic value ──
    # Owner Earnings is equity-level (Net Income already deducts interest & minority)
    # → no need to subtract debt or minority interest
    equity_value = pv_total + pv_terminal + cash + total_investments

    if outstanding_shares > 0:
        intrinsic_per_share = (equity_value * 1_000_000) / outstanding_shares
    else:
        intrinsic_per_share = 0

    margin_of_safety_price = intrinsic_per_share * 0.70  # 30% margin of safety

    return {
        'available': True,
        'owner_earnings': owner_earnings_avg,
        'net_income': net_income,
        'ni_label': ni_label,
        'da': da,
        'maintenance_capex': maintenance_capex,
        'avg_wc': avg_wc,
        'wc_change': wc,
        'discount_rate': discount_rate,
        'growth_phase1': growth_phase1,
        'terminal_growth': terminal_growth,
        'sustainable_growth': sustainable_growth,
        'avg_roe': avg_roe,
        'base_roe': base_roe,
        'roe_years': len(roe_vals_positive),
        'cash': cash,
        'total_investments': total_investments,
        'pv_cash_flows': pv_total,
        'pv_terminal': pv_terminal,
        'equity_value': equity_value,
        'intrinsic_per_share': intrinsic_per_share,
        'margin_of_safety_price': margin_of_safety_price,
        'outstanding_shares': outstanding_shares,
        'reported_currency': reported_currency,
        'projection': projection_table,
        'payout': payout,
        'payout_year_offset': payout_year_offset,
    }


def print_buffett_valuation(result, forex_rate=None, stock_currency=None):
    """Print Buffett Owner Earnings valuation results to terminal."""
    if not result.get('available'):
        print(f"\n{S.header('Buffett Owner Earnings Valuation')}")
        print(f"  {S.DIM}{result.get('reason', 'Not available')}{S.RESET}")
        return

    reported_currency = result.get('reported_currency', 'USD')
    need_convert = forex_rate and stock_currency and reported_currency != stock_currency

    print(f"\n{S.header('Buffett Owner Earnings Valuation')}")

    # Owner Earnings breakdown
    ni_label = result.get('ni_label', '归母净利润')
    print(f"\n  {S.label('Owner Earnings Breakdown')} ({reported_currency}, millions):")
    # Pad labels to align ':' — account for East Asian wide chars
    import unicodedata
    def _display_width(s):
        return sum(2 if unicodedata.east_asian_width(c) in ('F', 'W') else 1 for c in s)
    COL = 30  # target display width for label column
    ni_text = f"Net Income ({ni_label})"
    pad = COL - _display_width(ni_text)
    print(f"    {ni_text}{' ' * max(pad, 1)}: {result['net_income']:>12,.0f}")
    print(f"    {'(+) D&A':<{COL}}: {result['da']:>12,.0f}")
    print(f"    {'(-) Maintenance CapEx ≈D&A':<{COL}}: {result['maintenance_capex']:>12,.0f}")
    print(f"    {'(-) ΔWC (historical avg)':<{COL}}: {result['avg_wc']:>12,.0f}")
    print(f"    {S.BOLD}{'= Owner Earnings':<{COL}}: {result['owner_earnings']:>12,.0f}{S.RESET}")

    # Key assumptions
    print(f"\n  {S.label('Assumptions')}:")
    print(f"    Discount Rate (hurdle)    : {result['discount_rate']*100:.1f}%")
    print(f"    Growth Phase 1 (yr 1-5)   : {result['growth_phase1']*100:.1f}%")
    print(f"    Terminal Growth           : {result['terminal_growth']*100:.1f}%")
    avg_roe = result.get('avg_roe', 0)
    if avg_roe > 0:
        roe_note = f"avg {result['roe_years']}yr" if result.get('roe_years', 0) > 1 else ""
        print(f"    {S.DIM}ROE ({roe_note}): {avg_roe:.1f}% × Retention: {(100 - result['payout']):.0f}% → Sustainable: {result['sustainable_growth']*100:.1f}%{S.RESET}")
    payout_offset = result.get('payout_year_offset')
    if payout_offset is not None and payout_offset > 0:
        print(f"    {S.DIM}Payout Ratio: {result['payout']:.1f}% (from prior year, current unavailable){S.RESET}")

    # Valuation
    cash_inv = (result.get('cash', 0) or 0) + (result.get('total_investments', 0) or 0)
    print(f"\n  {S.label('Valuation')} ({reported_currency}, millions):")
    print(f"    PV of Owner Earnings (10yr): {result['pv_cash_flows']:>12,.0f}")
    print(f"    PV of Terminal Value       : {result['pv_terminal']:>12,.0f}")
    print(f"    + Cash & Investments       : {cash_inv:>12,.0f}")
    print(f"    {S.BOLD}= Equity Value             : {result['equity_value']:>12,.0f}{S.RESET}")

    # Per share
    intrinsic = result['intrinsic_per_share']
    mos = result['margin_of_safety_price']
    print(f"\n  {S.BOLD}{S.BRIGHT_GREEN}Intrinsic Value / Share ({reported_currency}) : {intrinsic:>12,.2f}{S.RESET}")
    if need_convert:
        converted_intrinsic = intrinsic * forex_rate
        converted_mos = mos * forex_rate
        print(f"  {S.BOLD}{S.BRIGHT_GREEN}Intrinsic Value / Share ({stock_currency}) : {converted_intrinsic:>12,.2f}{S.RESET}  {S.DIM}(× {forex_rate:.4f}){S.RESET}")
        print(f"  {S.BOLD}Margin of Safety Price ({stock_currency})  : {converted_mos:>12,.2f}{S.RESET}  {S.DIM}(30% discount){S.RESET}")
    else:
        print(f"  {S.BOLD}Margin of Safety Price         : {mos:>12,.2f}{S.RESET}  {S.DIM}(30% discount){S.RESET}")