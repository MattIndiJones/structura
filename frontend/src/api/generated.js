// Généré par scripts/generate_api_client.py depuis le schéma OpenAPI du serveur
// (P1-11). Ne pas modifier à la main : changer le contrat de réponse de la
// route (backend/app/api/responses.py), puis relancer le script. Un test
// backend échoue tant que ce fichier ne correspond plus au schéma.
import { apiFetch, apiErrorMessage } from '../utils/api.js'

/** Refus du serveur : le message lisible, le statut HTTP et le corps reçu. */
export class ApiError extends Error {
  constructor(message, status, body) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

async function call(method, path, { query, body } = {}) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query || {})) {
    if (value !== undefined && value !== null) params.append(key, String(value))
  }
  const url = params.toString() ? `${path}?${params}` : path
  const init = { method }
  if (body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(body)
  }
  const res = await apiFetch(url, init)
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new ApiError(apiErrorMessage(data, `Erreur ${res.status}`), res.status, data)
  return data
}

/**
 * @typedef {Object} AlertList
 * @property {number} unread
 * @property {Array<AlertRow>} alerts
 */

/**
 * @typedef {Object} AlertRow
 * @property {number} id
 * @property {(number|null)} [deal_id]
 * @property {string} deal_reference
 * @property {string} kind
 * @property {string} message
 * @property {boolean} read
 * @property {string} created_at
 */

/**
 * @typedef {Object} AmcStudySummary
 * @property {number} id
 * @property {string} isin
 * @property {string} product_name
 * @property {string} label
 * @property {string} folder
 * @property {string} created_at
 * @property {string} updated_at
 */

/**
 * @typedef {Object} AthenaBarrierAdjustment
 * @property {'minimum'|'exact'} objective
 * @property {number} target_coupon_rate
 * @property {number} maximum_barrier
 * @property {number} barrier_step
 */

/**
 * @typedef {Object} AthenaBarrierCheck
 * @property {'call'|'coupon'|'capital'} kind
 * @property {string} observation_date
 * @property {number} fixing
 * @property {number} initial_fixing
 * @property {number} ratio
 * @property {number} threshold
 * @property {boolean} condition_met
 */

/**
 * @typedef {Object} AthenaBatchTicket
 * @property {number} id
 * @property {'queued'|'running'|'completed'|'completed_with_failures'|'failed'|'cancelled'} status
 * @property {number} total_jobs
 * @property {string} request_key
 * @property {string} results_path
 */

/**
 * @typedef {Object} AthenaCouponClaim
 * @property {string} event_id
 * @property {string} observed_date
 * @property {string} payment_date
 * @property {number} amount
 * @property {'coupon'} kind
 * @property {(number|null)} [memory_periods]
 */

/**
 * @typedef {Object} AthenaFixedCoupon
 * @property {'fixed'} mode
 * @property {number} fixed_coupon
 */

/**
 * @typedef {Object} AthenaFixedQuote
 * @property {'fixed'} mode
 */

/**
 * @typedef {Object} AthenaFixing
 * @property {string} day
 * @property {number} spot
 * @property {string} reference
 * @property {(number|null)} [fx_spot]
 * @property {(string|null)} [fx_reference]
 */

/**
 * @typedef {Object} AthenaFxCapability
 * @property {'quanto'|'compo'} mode
 * @property {Array<'EUR'|'USD'|'GBP'|'JPY'|'CHF'>} currencies
 * @property {Array<string>} models
 * @property {Array<string>} payoffs
 */

/**
 * @typedef {Object} AthenaFxMarket
 * @property {number} asset_rate
 * @property {number} volatility
 * @property {number} correlation
 * @property {(number|null)} [spot]
 * @property {(string|null)} [reference]
 */

/**
 * @typedef {Object} AthenaGeneratedSchedule
 * @property {string} candidate_id
 * @property {string} theoretical_strike_date
 * @property {string} strike_date
 * @property {'none'|'market_closed'} strike_adjustment
 * @property {Array<ScheduledObservation>} observations
 * @property {string} schedule_reference
 */

/**
 * @typedef {Object} AthenaIssueBatch
 * @property {string} request_key
 * @property {string} [label]
 * @property {number} [max_workers]
 * @property {Array<AthenaIssueRequest>} jobs
 */

/**
 * @typedef {Object} AthenaIssueRequest
 * @property {string} note_id
 * @property {AthenaTerms} terms
 * @property {AthenaMarket} market
 * @property {AthenaPricing} pricing
 * @property {((AthenaFixedCoupon|AthenaSolvedCoupon)|null)} [coupon]
 * @property {((AthenaFixedQuote|AthenaSolvedQuote)|null)} [quote]
 * @property {number} initial_fixing
 * @property {string} initial_fixing_reference
 */

/**
 * @typedef {Object} AthenaLifecycleRequest
 * @property {AthenaVintage} vintage
 * @property {string} as_of
 * @property {Array<AthenaFixing>} fixings
 */

/**
 * @typedef {Object} AthenaLifecycleResult
 * @property {string} day
 * @property {string} note_id
 * @property {string} terms_reference
 * @property {string} receipt_id
 * @property {boolean} terminated
 * @property {'active'|'called'|'matured'} status
 * @property {(AthenaRedemption|null)} redemption
 * @property {(Array<AthenaCouponClaim>|null)} [coupon_claims]
 * @property {(Array<AthenaParticipationClaim>|null)} [participation_claims]
 * @property {(AthenaOptionSettlement|null)} [option_settlement]
 * @property {Array<AthenaBarrierCheck>} barriers
 * @property {Object<string, string>} fixing_references
 * @property {(Object<string, string>|null)} [fx_fixing_references]
 * @property {('quanto'|'compo'|null)} [fx_mode]
 * @property {('EUR'|'USD'|'GBP'|'JPY'|'CHF'|null)} [payment_currency]
 */

/**
 * @typedef {Object} AthenaMarkBatch
 * @property {string} request_key
 * @property {string} [label]
 * @property {number} [max_workers]
 * @property {Array<AthenaMarkRequest>} jobs
 */

/**
 * @typedef {Object} AthenaMarkRequest
 * @property {AthenaVintage} vintage
 * @property {AthenaMarket} market
 * @property {AthenaPricing} pricing
 * @property {Array<AthenaFixing>} fixings
 */

/**
 * @typedef {Object} AthenaMarket
 * @property {string} as_of
 * @property {string} reference
 * @property {number} spot
 * @property {number} rate
 * @property {number} volatility
 * @property {number} dividend_yield
 * @property {number} funding_spread
 * @property {(Array<Array<*>>|null)} [dividend_curve]
 * @property {(Array<Array<*>>|null)} [yield_curve]
 * @property {(Array<Array<*>>|null)} [funding_curve]
 * @property {(VolatilitySurfaceParams|null)} [vol_surface]
 * @property {(AthenaFxMarket|null)} [fx]
 */

/**
 * @typedef {Object} AthenaObservation
 * @property {string} observation_date
 * @property {string} payment_date
 */

/**
 * @typedef {Object} AthenaOptionSettlement
 * @property {string} event_id
 * @property {string} observed_date
 * @property {string} payment_date
 * @property {number} amount
 * @property {'option_payoff'} kind
 */

/**
 * @typedef {Object} AthenaParticipationClaim
 * @property {string} event_id
 * @property {string} observed_date
 * @property {string} payment_date
 * @property {number} amount
 * @property {'participation'} kind
 */

/**
 * @typedef {Object} AthenaPayoffCapability
 * @property {string} id
 * @property {string} version
 * @property {Array<string>} issue_models
 * @property {Array<string>} mtm_models
 */

/**
 * @typedef {Object} AthenaPricing
 * @property {'constant'|'heston'|'sabr'|'localvol'} [model]
 * @property {number} [n_paths]
 * @property {number} [seed]
 * @property {52|104|208} [steps_per_year]
 * @property {boolean} [antithetic]
 * @property {(number|null)} [v0]
 * @property {(number|null)} [kappa]
 * @property {(number|null)} [theta]
 * @property {(number|null)} [xi]
 * @property {(number|null)} [rho_h]
 * @property {(number|null)} [alpha]
 * @property {(number|null)} [beta]
 * @property {(number|null)} [rho]
 * @property {(number|null)} [nu]
 * @property {(number|null)} [skew]
 * @property {(number|null)} [curvature]
 */

/**
 * @typedef {Object} AthenaPricingCatalogue
 * @property {'athena-pricing-v1'} [version]
 * @property {string} default_model
 * @property {Array<AthenaPricingModel>} models
 * @property {Array<AthenaPayoffCapability>} payoffs
 * @property {Array<AthenaFxCapability>} fx_modes
 */

/**
 * @typedef {Object} AthenaPricingField
 * @property {string} name
 * @property {string} label
 * @property {string} help
 * @property {'integer'|'boolean'|'number'} kind
 * @property {(number|boolean)} default
 * @property {(Array<number>|null)} [choices]
 * @property {(number|null)} [minimum]
 * @property {(number|null)} [maximum]
 * @property {(number|null)} [scale]
 */

/**
 * @typedef {Object} AthenaPricingModel
 * @property {string} id
 * @property {string} label
 * @property {Array<AthenaPricingField>} fields
 * @property {Array<AthenaPricingField>} market_fields
 * @property {Array<'dividend_curve'|'yield_curve'|'funding_curve'>} market_curves
 * @property {boolean} [supports_vol_surface]
 * @property {(Array<AthenaSmileProfile>|null)} [smile_profiles]
 * @property {(number|null)} [reference_volatility]
 */

/**
 * @typedef {Object} AthenaRealizedVolatility
 * @property {'RMS_LOG_RETURNS'} [method]
 * @property {252} [window_sessions]
 * @property {252} [annualization]
 * @property {Array<AthenaVolatilityObservation>} observations
 */

/**
 * @typedef {Object} AthenaRealizedVolatilityRequest
 * @property {Array<AthenaVolatilityClose>} closes
 * @property {Array<string>} sessions
 */

/**
 * @typedef {Object} AthenaRedemption
 * @property {string} event_id
 * @property {string} observed_date
 * @property {string} payment_date
 * @property {number} amount
 * @property {('redemption'|null)} [kind]
 */

/**
 * @typedef {Object} AthenaScheduleBatch
 * @property {string} calendar_reference
 * @property {Array<AthenaGeneratedSchedule>} schedules
 */

/**
 * @typedef {Object} AthenaScheduleCandidate
 * @property {string} candidate_id
 * @property {string} theoretical_strike_date
 */

/**
 * @typedef {Object} AthenaScheduleRequest
 * @property {'SX5E'} underlying
 * @property {'following'} convention
 * @property {'XEUR'} fixing_calendar
 * @property {'TARGET'} settlement_calendar
 * @property {'effective_strike'} anchor
 * @property {number} maturity_months
 * @property {1|3|6|12} observation_months
 * @property {(number|null)} [first_call_months]
 * @property {boolean} single_maturity
 * @property {number} settlement_lag
 * @property {Array<AthenaScheduleCandidate>} candidates
 */

/**
 * Automatic SSVI presets matching frontend/src/utils/volSurface.js.
 *
 * A dated ATM volatility is supplied by the caller, never by a preset.
 * @typedef {Object} AthenaSmileProfile
 * @property {'index'|'equity'} id
 * @property {string} label
 * @property {number} rho
 * @property {number} eta
 * @property {number} [shape_scale]
 * @property {number} [max_expiry]
 * @property {Array<number>} [tenors]
 */

/**
 * @typedef {Object} AthenaSolvedCoupon
 * @property {'solve_to_target'} mode
 * @property {number} target_price
 * @property {number} min_coupon
 * @property {number} max_coupon
 * @property {(AthenaBarrierAdjustment|null)} [barrier_adjustment]
 * @property {number} [price_tolerance]
 */

/**
 * @typedef {Object} AthenaSolvedQuote
 * @property {'solve_to_target'} mode
 * @property {'participation'|'redemption_cap'|'single_coupon'} quantity
 * @property {number} target_price
 * @property {number} minimum
 * @property {number} maximum
 * @property {number} [price_tolerance]
 */

/**
 * @typedef {Object} AthenaTerms
 * @property {string} strike_date
 * @property {Array<AthenaObservation>} observations
 * @property {string} calendar_reference
 * @property {1|3|6|12} [observation_months]
 * @property {(number|null)} [first_call_months]
 * @property {number} [call_barrier]
 * @property {(Array<number>|null)} [call_barriers]
 * @property {number} [protection_barrier]
 * @property {(number|null)} [coupon_barrier]
 * @property {(boolean|null)} [coupon_memory]
 * @property {(boolean|null)} [reverse_convertible]
 * @property {(number|null)} [maturity_years]
 * @property {(number|null)} [maturity_months]
 * @property {((CapitalGuaranteedPayoff|BoosterPayoff|AutocallGearPutPayoff|EuropeanPutPayoff|EuropeanCallPayoff)|null)} [payoff]
 * @property {number} [settlement_lag]
 * @property {'SX5E'} [underlying]
 * @property {'EUR'|'USD'|'GBP'|'JPY'|'CHF'} [currency]
 * @property {('quanto'|'compo'|null)} [fx_mode]
 */

/**
 * @typedef {Object} AthenaVintage
 * @property {string} note_id
 * @property {AthenaTerms} terms
 * @property {number} initial_fixing
 * @property {string} initial_fixing_reference
 * @property {(number|null)} [annual_coupon]
 * @property {(number|null)} [initial_fx_spot]
 * @property {(string|null)} [initial_fx_reference]
 */

/**
 * @typedef {Object} AthenaVolatilityClose
 * @property {string} day
 * @property {number} close
 */

/**
 * @typedef {Object} AthenaVolatilityObservation
 * @property {string} day
 * @property {number} volatility
 */

/**
 * @typedef {Object} AutocallGearPutPayoff
 * @property {'autocall-gear-put-sx5e'} id
 * @property {number} put_strike
 * @property {number} gearing
 * @property {(number|null)} [single_coupon]
 */

/**
 * Underlying comparator — backtest the same script against a pool of
 * candidate underlyings, one at a time, then (if basket_size > 1) against
 * combinations drawn from the best `shortlist_n` single performers only —
 * testing every C(N, basket_size) combination is combinatorially
 * infeasible for any non-trivial candidate pool.
 * @typedef {Object} BacktestCompareRequest
 * @property {string} script
 * @property {Array<UnderlyingParams>} candidates
 * @property {number} [r]
 * @property {number} [T]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Object} [constats]
 * @property {(string|null)} [anchor]
 * @property {number} [basket_size]
 * @property {number} [shortlist_n]
 * @property {(string|null)} [start_date]
 * @property {(string|null)} [end_date]
 * @property {string} [history_mode]
 * @property {number} [max_delay_days]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [settlement_ccy]
 * @property {number} [freq]
 * @property {number} [invest_pct]
 * @property {number} [rf_rate]
 */

/**
 * @typedef {Object} BacktestRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {(string|null)} [start_date]
 * @property {(string|null)} [end_date]
 * @property {string} [history_mode]
 * @property {number} [max_delay_days]
 * @property {number} [freq]
 * @property {number} [invest_pct]
 * @property {number} [rf_rate]
 */

/**
 * @typedef {Object} BoosterPayoff
 * @property {'booster-sx5e'} id
 * @property {(number|null)} [participation]
 * @property {(number|null)} [redemption_cap]
 */

/**
 * How a date that is not a business day is moved onto one.
 * @typedef {'following'|'modified_following'|'preceding'|'modified_preceding'|'none'} BusinessDayConvention
 */

/**
 * Resolve one date against a settlement calendar.
 *
 * Serves the two things a UI needs and cannot compute itself: moving a typed
 * date onto a business day according to a chosen convention, and proposing a
 * date N business days after another one (a settlement lag).
 * @typedef {Object} BusinessDayRequest
 * @property {(Array<string>|null)} [observation_calendars]
 * @property {(string|null)} [observation_join]
 * @property {(Array<string>|null)} [settlement_calendars]
 * @property {(string|null)} [settlement_join]
 * @property {string} date
 * @property {string} [currency]
 * @property {string} [convention]
 * @property {number} [business_days]
 * @property {number} [settlement_lag]
 */

/**
 * @typedef {Object} CDSPremiumLegTerms
 * @property {string} calendar
 * @property {BusinessDayConvention} business_day_convention
 * @property {number} frequency_months
 * @property {number} payment_lag_business_days
 * @property {'ACT/360'} day_count
 * @property {(number|null)} coupon_bps
 */

/**
 * @typedef {Object} CDSTerms
 * @property {2} schema_version
 * @property {'native'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {(string|null)} [effective_date]
 * @property {(string|null)} [maturity_date]
 * @property {'CDS'} instrument_type
 * @property {(string|null)} [trade_date]
 * @property {string} reference_entity_id
 * @property {string} seniority
 * @property {string} documentation
 * @property {string} restructuring
 * @property {CDSPremiumLegTerms} premium_leg
 * @property {number} step_in_lag_calendar_days
 * @property {number} cash_settlement_lag_business_days
 * @property {boolean} accrued_on_default
 */

/**
 * @typedef {Object} CLNCouponLegTerms
 * @property {string} calendar
 * @property {BusinessDayConvention} business_day_convention
 * @property {number} frequency_months
 * @property {number} payment_lag_business_days
 * @property {'ACT/360'|'30E/360'} day_count
 * @property {(number|null)} coupon_rate
 */

/**
 * @typedef {Object} CLNTerms
 * @property {2} schema_version
 * @property {'native'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {(string|null)} [effective_date]
 * @property {(string|null)} [maturity_date]
 * @property {'CLN'} instrument_type
 * @property {string} issuer_reference
 * @property {string} reference_entity_id
 * @property {string} seniority
 * @property {string} documentation
 * @property {string} restructuring
 * @property {CLNCouponLegTerms} fixed_leg
 * @property {number} redemption_fraction
 * @property {'survival_through_accrual_end'} coupon_entitlement
 * @property {'none'} coupon_on_default
 * @property {'nominal_times_recovery'} default_redemption
 * @property {number} default_settlement_lag_calendar_days
 */

/**
 * @typedef {Object} CalculationRef
 * @property {number} id
 * @property {number} terms_version
 * @property {string} kind
 * @property {string} calculated_at
 * @property {(string|null)} [valuation_date]
 * @property {(number|null)} [price]
 * @property {string} source
 * @property {('frn_clean_price'|'irs_net_pv'|'cds_clean_price'|'cln_clean_price'|'credit_pv'|'exotic_economic_pv'|null)} [measure]
 * @property {('per_100_notional'|'EUR'|null)} [price_unit]
 * @property {(number|null)} [nominal]
 * @property {('BUY'|'SELL'|null)} [side]
 */

/**
 * @typedef {Object} CalendarCatalog
 * @property {Array<string>} codes
 * @property {Array<string>} observation_codes
 * @property {Array<string>} settlement_codes
 * @property {Array<string>} joins
 */

/**
 * @typedef {Object} CalibrationRequest
 * @property {VolatilitySurfaceParams} surface
 * @property {string} model
 * @property {number} horizon
 * @property {number} [rate]
 * @property {number} [dividend]
 * @property {(HestonFit|null)} [heston_fit]
 */

/**
 * @typedef {Object} CapitalGuaranteedPayoff
 * @property {'capital-guaranteed-sx5e'} id
 * @property {number} participation_strike
 * @property {(number|null)} [participation]
 */

/**
 * @typedef {Object} ClnResearchMarket
 * @property {'cln_research'} [kind]
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_date
 * @property {string} reference_entity_id
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {string} validated_at
 * @property {number} ois_rate
 * @property {number} [funding_bps]
 * @property {(number|null)} [hazard_rate]
 * @property {(number|null)} [pricing_recovery_fraction]
 * @property {(string|null)} [default_id]
 * @property {Array<(SyntheticDefaultFact|SyntheticRecoveryFact|SyntheticSettlementFact)>} [credit_facts]
 * @property {(string|null)} [settlement_date]
 * @property {Array<backend__app__core__product__rates_market__PaymentConfirmation>} [payments]
 */

/**
 * @typedef {Object} CommercialContext
 * @property {(number|null)} [client_id]
 * @property {(number|null)} [mandate_id]
 * @property {(number|null)} [opportunity_id]
 * @property {(number|null)} [primary_affiliation_id]
 */

/**
 * @typedef {Object} ContractParameter
 * @property {string} name
 * @property {(number|Array<(number|null)>|null)} value
 * @property {boolean} is_pct
 * @property {'scalar'|'array'} kind
 * @property {string} [description]
 */

/**
 * @typedef {Object} ContractProfileChoice
 * @property {string} flow_id
 * @property {'rate_fraction'|'spread_fraction'|'occupation_fraction'|'recovery_fraction'|'fixed'} axis
 * @property {'template'|'payscript'|'credit_gross_default'} calculation
 * @property {(number|null)} [payment_time]
 */

/**
 * @typedef {Object} ContractProfilePoint
 * @property {number} x
 * @property {number} amount_eur
 * @property {number} amount_per_100
 */

/**
 * @typedef {Object} CreditArchiveResponse
 * @property {CreditResult} result
 * @property {CreditContext} context
 * @property {Object} receipt
 * @property {Array<string>} [warnings]
 * @property {number} calculation_id
 */

/**
 * @typedef {Object} CreditAssumptions
 * @property {(number|null)} [pricing_recovery_fraction]
 * @property {number} [funding_bps]
 */

/**
 * @typedef {Object} CreditCalendar
 * @property {'civil_unadjusted_act365f'} convention
 * @property {string} protection_start_date
 * @property {string} protection_end_date
 * @property {number} default_settlement_lag_days
 * @property {(string|null)} [principal_payment_date]
 * @property {Array<CreditCouponDates>} coupons
 */

/**
 * @typedef {Object} CreditContext
 * @property {1} [version]
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {(number|null)} product_id
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {number} nominal
 * @property {'BUY'|'SELL'} side
 * @property {FrozenObject-Output} market
 * @property {string} fingerprint
 */

/**
 * @typedef {Object} CreditContingentFlow
 * @property {'protection'|'accrual_on_default'|'default_redemption'} kind
 * @property {number} trigger_rank
 * @property {string} earliest_payment_date
 * @property {string} latest_payment_date
 * @property {number} pv_eur
 */

/**
 * @typedef {Object} CreditContractSchedule
 * @property {'civil_unadjusted_act365f'} convention
 * @property {string} origin_date
 * @property {string} protection_start_date
 * @property {string} protection_end_date
 * @property {number} default_settlement_lag_days
 * @property {Array<CreditDatedFlow>} flows
 * @property {Array<CreditContingentFlow>} contingent_flows
 */

/**
 * @typedef {Object} CreditCoupon
 * @property {number} start
 * @property {number} end
 * @property {number} payment
 * @property {number} year_fraction
 * @property {(number|null)} [observation]
 */

/**
 * @typedef {Object} CreditCouponDates
 * @property {string} accrual_start_date
 * @property {string} accrual_end_date
 * @property {string} observation_date
 * @property {string} payment_date
 */

/**
 * @typedef {Object} CreditDatedFlow
 * @property {string} flow_id
 * @property {'premium'|'coupon'|'principal'} kind
 * @property {(string|null)} [accrual_start_date]
 * @property {(string|null)} [accrual_end_date]
 * @property {string} observation_date
 * @property {string} payment_date
 * @property {(number|null)} [year_fraction]
 * @property {number} amount_if_payable_eur
 * @property {number} expected_amount_eur
 * @property {number} pv_eur
 * @property {number} payable_probability
 */

/**
 * @typedef {Object} CreditDefault
 * @property {string} reference_entity_id
 * @property {string} effect_date
 * @property {'credit_default'} kind
 */

/**
 * @typedef {Object} CreditDefaultContext
 * @property {1} [schema_version]
 * @property {'credit_default'} [kind]
 * @property {'synthetic_credit_recipe_v1'} [policy]
 * @property {'CDS'|'CLN'} instrument_type
 * @property {string} reference_entity_id
 * @property {(number|null)} product_id
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} position_side
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {CreditDefaultDiscount} discount
 * @property {SyntheticCreditSelection} facts
 * @property {(string|null)} planned_settlement_date
 * @property {(CreditDefaultPaidBasis|null)} [paid_basis]
 * @property {Array<SelectedPaymentConfirmation>} [prior_coupon_payments]
 * @property {string} fingerprint
 */

/**
 * @typedef {Object} CreditDefaultDiscount
 * @property {number} ois_rate
 * @property {number} cln_funding_bps
 * @property {'flat_continuous_ACT/365F'} [convention]
 * @property {'face_at_valuation_date'} [overdue_treatment]
 */

/**
 * @typedef {Object} CreditDefaultFlow
 * @property {string} flow_id
 * @property {'protection'|'accrued_premium'|'recovery_redemption'|'default_settlement'|'earned_coupon'} kind
 * @property {'due'|'past_due'|'paid'} state
 * @property {string} scheduled_date
 * @property {(string|null)} [paid_date]
 * @property {number} amount_eur
 * @property {number} pv_eur
 * @property {(string|null)} [payment_fact_id]
 * @property {(number|null)} [payment_version]
 */

/**
 * @typedef {Object} CreditDefaultMeasure
 * @property {'credit_pv'} [kind]
 * @property {'EUR'} [unit]
 * @property {(number|null)} value
 */

/**
 * @typedef {Object} CreditDefaultPaidBasis
 * @property {SyntheticDefaultFact} default
 * @property {SyntheticRecoveryFact} recovery
 */

/**
 * @typedef {Object} CreditDefaultResult
 * @property {1} [schema_version]
 * @property {'synthetic-credit-default-v1'} [engine_version]
 * @property {'synthetic'} [market_quality]
 * @property {(number|null)} product_id
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} context_fingerprint
 * @property {'CDS'|'CLN'} instrument_type
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} position_side
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {(string|null)} [default_date]
 * @property {(string|null)} [default_known_at]
 * @property {(number|null)} [recovery_fraction]
 * @property {(number|null)} [accrued_days_at_default]
 * @property {(number|null)} contingent_pv_eur
 * @property {number} claim_pv_eur
 * @property {(number|null)} economic_pv_eur
 * @property {(number|null)} net_due_eur
 * @property {number} realized_cash_eur
 * @property {number} cash_on_value_date_eur
 * @property {(CreditDefaultFlow|null)} [settlement_flow]
 * @property {Array<CreditDefaultFlow>} [components]
 * @property {Array<CreditDefaultFlow>} [earned_coupon_flows]
 * @property {CreditDefaultMeasure} measure
 */

/**
 * @typedef {Object} CreditFactTarget
 * @property {string} event_id
 * @property {'credit_default'|'credit_recovery'|'credit_settlement'} kind
 * @property {string} reference_entity_id
 * @property {string} earliest_effect_date
 * @property {(number|null)} [expected_amount_eur]
 */

/**
 * @typedef {Object} CreditFlow
 * @property {string} flow_id
 * @property {string} label
 * @property {string} state
 * @property {(string|null)} [payment_date]
 * @property {(number|null)} [time_years]
 * @property {(number|null)} [amount_eur]
 * @property {(number|null)} [pv_eur]
 */

/**
 * @typedef {Object} CreditMcContract
 * @property {'cds'|'cln'|'basket_cds'} kind
 * @property {number} nominal_eur
 * @property {number} maturity_years
 * @property {Array<CreditCoupon>} coupons
 * @property {number} coupon_bps
 * @property {'BUY'|'SELL'} side
 * @property {number} [protected_from]
 * @property {number} [initial_accrued_fraction]
 * @property {number} [default_settlement_delay_years]
 * @property {(number|null)} [principal_payment_years]
 * @property {(number|null)} [trigger_rank]
 * @property {'reference_entity_id'} [tie_break]
 * @property {(ExoticCreditScript|null)} [payscript]
 */

/**
 * @typedef {Object} CreditMcEstimate
 * @property {CreditMcStatistic} clean_pv_eur
 * @property {CreditMcStatistic} dirty_pv_eur
 * @property {CreditMcStatistic} trigger_probability
 * @property {(CreditMcStatistic|null)} [protection_pv_eur]
 * @property {(CreditMcStatistic|null)} [scheduled_premium_pv_eur]
 * @property {(CreditMcStatistic|null)} [accrual_on_default_pv_eur]
 * @property {(CreditMcStatistic|null)} [coupon_pv_eur]
 * @property {(CreditMcStatistic|null)} [survival_principal_pv_eur]
 * @property {(CreditMcStatistic|null)} [default_redemption_pv_eur]
 */

/**
 * @typedef {Object} CreditMcFrequency
 * @property {number} defaults_at_maturity
 * @property {CreditMcStatistic} estimate
 * @property {number} reference
 */

/**
 * @typedef {Object} CreditMcMarginal
 * @property {string} reference_entity_id
 * @property {SurvivalCurve} curve
 * @property {number} recovery_fraction
 * @property {number} [loading]
 * @property {string} source_id
 * @property {number} source_version
 */

/**
 * @typedef {Object} CreditMcMarket
 * @property {'synthetic'} [quality]
 * @property {string} source_id
 * @property {number} source_version
 * @property {number} discount_rate
 * @property {number} [funding_bps]
 * @property {Array<CreditMcMarginal>} marginals
 * @property {'independence'|'gaussian_one_factor'} [dependence_model]
 * @property {(string|null)} [dependence_source_id]
 * @property {(number|null)} [dependence_source_version]
 */

/**
 * @typedef {Object} CreditMcProvenance
 * @property {'eur-credit-exact-default-mc-v1'} [engine_version]
 * @property {string} request_fingerprint
 * @property {string} market_fingerprint
 * @property {(string|null)} [state_fingerprint]
 * @property {'initial_all_names_alive'|'single_name_survivor_curve'|'resolved_lot3_facts'} state_policy
 * @property {(string|null)} [draw_fingerprint]
 * @property {('numpy.PCG64'|null)} sampler
 * @property {('plain'|'conditional_single_name'|null)} estimator
 * @property {(number|null)} seed
 * @property {string} numpy_version
 * @property {string} scipy_version
 * @property {number} independent_samples
 * @property {'independent_rows_names_sorted_by_reference_entity_id'} stream_partition
 * @property {0} [time_discretization_years]
 * @property {('independence'|'gaussian_one_factor'|null)} dependence_model
 * @property {Array<string>} member_order
 * @property {Array<Array<number>>} [gaussian_asset_correlation]
 */

/**
 * @typedef {Object} CreditMcRealized
 * @property {Product-Input} product
 * @property {CreditDefaultContext} context
 */

/**
 * @typedef {Object} CreditMcReference
 * @property {'lot3_analytical'|'independent_poisson_binomial'|'gaussian_factor_quadrature'|'perfect_dependence_limit'} method
 * @property {number} clean_pv_eur
 * @property {number} dirty_pv_eur
 * @property {number} trigger_probability
 * @property {(number|null)} [protection_pv_eur]
 * @property {(number|null)} [scheduled_premium_pv_eur]
 * @property {(number|null)} [accrual_on_default_pv_eur]
 * @property {(number|null)} [coupon_pv_eur]
 * @property {(number|null)} [survival_principal_pv_eur]
 * @property {(number|null)} [default_redemption_pv_eur]
 * @property {number} [quadrature_error_estimate_eur]
 * @property {('payscript_effective_amounts'|null)} [payoff_basis]
 */

/**
 * @typedef {Object} CreditMcRequest
 * @property {1} [schema_version]
 * @property {CreditMcContract} contract
 * @property {CreditMcMarket} market
 * @property {CreditMcSettings} settings
 * @property {(CreditMcRealized|null)} [realized]
 */

/**
 * @typedef {Object} CreditMcResult
 * @property {1} [schema_version]
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {(CreditPayoffEvidence|null)} [payscript_metadata]
 * @property {(CreditContractSchedule|null)} [contract_schedule]
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {(CreditMcEstimate|null)} [estimate]
 * @property {(CreditMcReference|null)} [reference]
 * @property {Array<CreditMcSurvival>} [survival]
 * @property {Array<CreditMcFrequency>} [default_count_at_maturity]
 * @property {(CreditDefaultResult|null)} [realized]
 * @property {CreditMcProvenance} provenance
 */

/**
 * @typedef {Object} CreditMcSettings
 * @property {number} paths
 * @property {number} seed
 * @property {'plain'|'conditional_single_name'} [estimator]
 */

/**
 * @typedef {Object} CreditMcStatistic
 * @property {number} mean
 * @property {number} standard_error
 * @property {number} ci95_half_width
 */

/**
 * @typedef {Object} CreditMcSurvival
 * @property {number} time_years
 * @property {CreditMcStatistic} estimate
 * @property {number} reference
 */

/**
 * @typedef {Object} CreditMeasure
 * @property {'cds_clean_price'|'cln_clean_price'|'credit_pv'} kind
 * @property {'EUR'|'per_100_notional'} unit
 * @property {(number|null)} value
 */

/**
 * @typedef {Object} CreditMetric
 * @property {string} key
 * @property {string} label
 * @property {(number|null)} value
 * @property {'EUR'|'bp'|'fraction'|'per_100_notional'|'days'|'years'|'factor'} unit
 */

/**
 * @typedef {Object} CreditPayoffEvidence
 * @property {'credit-exotic-payoff-v1'} [profile]
 * @property {(CreditScriptMetadata|null)} [coupon]
 * @property {(CreditScriptMetadata|null)} [default]
 * @property {number} effective_coupon_rate
 * @property {Array<CreditScriptMemberAmount>} member_amounts
 */

/**
 * @typedef {Object} CreditPriceRequest
 * @property {('INITIAL-DATED'|'ISDA-50'|'ISDA-100'|'ISDA-150'|'SURVIVAL-PAR'|'SURVIVAL-UPFRONT'|'JULY-BEFORE'|'JULY-PENDING'|'JULY-DUE'|'JULY-PAID'|'JULY-ZERO'|null)} [case]
 * @property {(number|null)} [context_id]
 * @property {((CDSTerms|CLNTerms)|null)} [terms]
 * @property {(TradeIntent|null)} [intent]
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [expected_revision]
 * @property {(number|null)} [expected_terms_version]
 * @property {CreditAssumptions} [assumptions]
 */

/**
 * @typedef {Object} CreditPriceResponse
 * @property {CreditResult} result
 * @property {CreditContext} context
 * @property {Object} receipt
 * @property {Array<string>} [warnings]
 */

/**
 * @typedef {Object} CreditRecovery
 * @property {string} reference_entity_id
 * @property {string} effect_date
 * @property {'credit_recovery'} kind
 * @property {number} recovery_fraction
 */

/**
 * @typedef {Object} CreditResult
 * @property {'CDS'|'CLN'} instrument_type
 * @property {'INITIAL-DATED'|'ISDA-50'|'ISDA-100'|'ISDA-150'|'SURVIVAL-PAR'|'SURVIVAL-UPFRONT'|'JULY-BEFORE'|'JULY-PENDING'|'JULY-DUE'|'JULY-PAID'|'JULY-ZERO'} scenario_id
 * @property {'isda_converter'|'piecewise_survival'|'default_case'} mode
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {'published_historical_benchmark'|'synthetic'} market_quality
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} side
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {CreditMeasure} measure
 * @property {Array<CreditMetric>} metrics
 * @property {Array<CreditMetric>} [sensitivities]
 * @property {Array<CreditFlow>} [flows]
 * @property {Array<SurvivalPillar>} [calibration]
 * @property {Array<FrozenObject-Output>} [events]
 */

/**
 * @typedef {Object} CreditRetentionRequest
 * @property {string} command_key
 * @property {number} expected_revision
 * @property {Object} receipt
 */

/**
 * @typedef {Object} CreditRetentionResponse
 * @property {number} calculation_id
 * @property {Product-Output} product
 */

/**
 * @typedef {Object} CreditScriptMemberAmount
 * @property {string} reference_entity_id
 * @property {number} recovery_fraction
 * @property {number} payout_fraction
 */

/**
 * @typedef {Object} CreditScriptMetadata
 * @property {'credit-exotic-payoff-v1'} [profile]
 * @property {string} source_hash
 * @property {'CDS_PREMIUM'|'CLN_COUPON'|'CDS_PROTECTION'|'CLN_DEFAULT_REDEMPTION'} event
 * @property {Array<string>} observables
 * @property {Array<RatesScriptParameter>} parameters
 * @property {string} label
 * @property {'annual_fraction_of_nominal'|'fraction_of_nominal'} output_unit
 */

/**
 * @typedef {Object} CreditScriptSource
 * @property {string} source
 * @property {FrozenObject-Input} [parameters]
 */

/**
 * @typedef {Object} CreditSettlement
 * @property {string} reference_entity_id
 * @property {string} effect_date
 * @property {'credit_settlement'} kind
 * @property {number} amount_eur
 */

/**
 * @typedef {Object} CurrentUser
 * @property {boolean} admin_workbench
 * @property {boolean} development_admin_enabled
 * @property {(string|null)} [platform_url]
 * @property {number} id
 * @property {string} username
 * @property {string} email
 * @property {boolean} password_change_required
 * @property {string} role
 * @property {(number|null)} [entity_id]
 * @property {string} profile
 * @property {Array<string>} capabilities
 * @property {(Object|null)} [installation]
 * @property {boolean} developer_access
 * @property {(Object|null)} [developer_origin]
 * @property {boolean} amendment_four_eyes
 * @property {boolean} read_only
 * @property {(Object|null)} [consultation]
 */

/**
 * @typedef {Object} CurvePillar
 * @property {string} date
 * @property {number} factor
 */

/**
 * @typedef {Object} DealCouponTerm
 * @property {string} name
 * @property {(number|Array<number>)} value
 * @property {boolean} is_pct
 * @property {string} desc
 */

/**
 * @typedef {Object} DealDetail
 * @property {number} id
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [product_terms_version]
 * @property {string} reference
 * @property {(number|null)} [entity_id]
 * @property {number} user_id
 * @property {(number|null)} [counterparty_id]
 * @property {(Object|null)} [legal_identity_exception]
 * @property {(number|null)} [ccr_netting_set_id]
 * @property {(number|null)} [uat_batch_id]
 * @property {(number|null)} [indicative_id]
 * @property {(number|null)} [rfq_id]
 * @property {(Object|null)} [rfq_provenance]
 * @property {(number|null)} [client_id]
 * @property {string} market_data_provider
 * @property {(number|null)} [opportunity_id]
 * @property {(number|null)} [primary_affiliation_id]
 * @property {(number|null)} [mandate_id]
 * @property {(Object|null)} [client_provenance]
 * @property {(Object|null)} [client_attribution_current]
 * @property {(string|null)} [transaction_format]
 * @property {(string|null)} [instrument_family]
 * @property {(string|null)} [payoff_family]
 * @property {(string|null)} [payoff_description]
 * @property {(string|null)} [documentation_reference]
 * @property {(string|null)} [commercial_reason]
 * @property {Array<number>} portfolio_ids
 * @property {(number|null)} [portfolio_id]
 * @property {string} sens
 * @property {string} contrepartie
 * @property {string} devise
 * @property {(string|null)} [product_type]
 * @property {(string|null)} [fixing_policy]
 * @property {number} nominal
 * @property {number} fair_value
 * @property {number} price_traded
 * @property {number} margin
 * @property {(string|null)} [trade_date]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [maturity_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [risk_terminal_date]
 * @property {number} T
 * @property {(number|null)} [realized_payout]
 * @property {(number|null)} [settlement_amount]
 * @property {(string|null)} [settlement_date]
 * @property {(string|null)} [resolution_outcome]
 * @property {Array<Object>} underlyings
 * @property {Object} market_snapshot
 * @property {Object} greeks
 * @property {(string|null)} [greeks_computed_at]
 * @property {(number|null)} [latest_valuation_run_id]
 * @property {string} status
 * @property {(string|null)} [pending_fixing_date]
 * @property {(Array<DealCouponTerm>|null)} [autocall_coupons]
 * @property {(number|null)} [contract_version]
 * @property {(number|null)} [script_id]
 * @property {string} script_snapshot
 * @property {string} created_at
 * @property {string} updated_at
 * @property {Array<DealEventRow>} events
 * @property {(Object|null)} [schedule]
 * @property {(Object|null)} [frozen_schedule]
 * @property {'FROZEN'|'UNAVAILABLE'} calendar_status
 * @property {*} [terms]
 * @property {*} [flags]
 * @property {Array<Object>} lifecycle_proposals
 * @property {Array<Object>} amendment_requests
 */

/**
 * api/deals/serializers._event_row, with the event's fixing versions.
 * @typedef {Object} DealEventRow
 * @property {number} id
 * @property {number} deal_id
 * @property {number} event_index
 * @property {string} event_date
 * @property {number} t_years
 * @property {(number|null)} [parent_event_id]
 * @property {(string|null)} [reduction]
 * @property {Object} spots
 * @property {Object} indicative_spots
 * @property {string} source
 * @property {string} status
 * @property {string} fixing_status
 * @property {string} data_category
 * @property {(number|null)} [current_fixing_version_id]
 * @property {(number|null)} [fixing_version]
 * @property {(number|null)} [fixing_entered_by]
 * @property {(string|null)} [fixing_entered_at]
 * @property {(string|null)} [fixing_provider]
 * @property {(string|null)} [fixing_source_type]
 * @property {(string|null)} [fixing_external_reference]
 * @property {(string|null)} [fixing_observed_at]
 * @property {(string|null)} [fixing_venue]
 * @property {(string|null)} [fixing_calendar]
 * @property {(string|null)} [fixing_timezone]
 * @property {(string|null)} [fixing_evidence_sha256]
 * @property {(string|null)} [fixing_record_sha256]
 * @property {(string|null)} [fixing_reason]
 * @property {(number|null)} [validated_by]
 * @property {(string|null)} [validated_at]
 * @property {(string|null)} [applied_at]
 * @property {string} label
 * @property {Array<Object>} [fixing_versions]
 */

/**
 * Residual MtM of a booked deal (core/deal_valuation.mtm_core), staged as
 * a valuation run. Its market and provenance blocks follow the engine.
 * @typedef {Object} DealMtm
 * @property {(number|null)} [mtm]
 * @property {(Array<number>|null)} [ic95]
 * @property {(string|null)} [valuation_date]
 * @property {(Object|null)} [market_used]
 * @property {(boolean|null)} [resolved_pending]
 * @property {(string|null)} [message]
 */

/**
 * api/deals/serializers._deal_row.
 * @typedef {Object} DealRow
 * @property {number} id
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [product_terms_version]
 * @property {string} reference
 * @property {(number|null)} [entity_id]
 * @property {number} user_id
 * @property {(number|null)} [counterparty_id]
 * @property {(Object|null)} [legal_identity_exception]
 * @property {(number|null)} [ccr_netting_set_id]
 * @property {(number|null)} [uat_batch_id]
 * @property {(number|null)} [indicative_id]
 * @property {(number|null)} [rfq_id]
 * @property {(Object|null)} [rfq_provenance]
 * @property {(number|null)} [client_id]
 * @property {string} market_data_provider
 * @property {(number|null)} [opportunity_id]
 * @property {(number|null)} [primary_affiliation_id]
 * @property {(number|null)} [mandate_id]
 * @property {(Object|null)} [client_provenance]
 * @property {(Object|null)} [client_attribution_current]
 * @property {(string|null)} [transaction_format]
 * @property {(string|null)} [instrument_family]
 * @property {(string|null)} [payoff_family]
 * @property {(string|null)} [payoff_description]
 * @property {(string|null)} [documentation_reference]
 * @property {(string|null)} [commercial_reason]
 * @property {Array<number>} portfolio_ids
 * @property {(number|null)} [portfolio_id]
 * @property {string} sens
 * @property {string} contrepartie
 * @property {string} devise
 * @property {(string|null)} [product_type]
 * @property {(string|null)} [fixing_policy]
 * @property {number} nominal
 * @property {number} fair_value
 * @property {number} price_traded
 * @property {number} margin
 * @property {(string|null)} [trade_date]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [maturity_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [risk_terminal_date]
 * @property {number} T
 * @property {(number|null)} [realized_payout]
 * @property {(number|null)} [settlement_amount]
 * @property {(string|null)} [settlement_date]
 * @property {(string|null)} [resolution_outcome]
 * @property {Array<Object>} underlyings
 * @property {Object} market_snapshot
 * @property {Object} greeks
 * @property {(string|null)} [greeks_computed_at]
 * @property {(number|null)} [latest_valuation_run_id]
 * @property {string} status
 * @property {(string|null)} [pending_fixing_date]
 * @property {(Array<DealCouponTerm>|null)} [autocall_coupons]
 * @property {(number|null)} [contract_version]
 * @property {(number|null)} [script_id]
 * @property {string} script_snapshot
 * @property {string} created_at
 * @property {string} updated_at
 */

/**
 * @typedef {Object} EligibleCounterparty
 * @property {number} id
 * @property {string} name
 * @property {(string|null)} [country]
 */

/**
 * @typedef {Object} EmtIndicativeCall
 * @property {'emt'} report
 * @property {Object} receipt
 * @property {TargetMarketDecision} decision
 */

/**
 * @typedef {Object} EuriborFixing
 * @property {number} version
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'validated'|'indicative'} status
 * @property {string} fixing_id
 * @property {string} observation_date
 * @property {string} currency
 * @property {string} index
 * @property {string} tenor
 * @property {number} rate
 * @property {'decimal_fraction'} [rate_unit]
 * @property {(string|null)} [supersedes]
 * @property {(string|null)} [ingested_at]
 */

/**
 * @typedef {Object} EuriborLegTerms
 * @property {string} calendar
 * @property {BusinessDayConvention} business_day_convention
 * @property {number} frequency_months
 * @property {number} payment_lag_business_days
 * @property {'EURIBOR_3M'} index
 * @property {'ACT/360'} day_count
 * @property {(number|null)} margin_bps
 * @property {string} fixing_calendar
 * @property {number} fixing_lag_business_days
 */

/**
 * @typedef {Object} EuropeanCallPayoff
 * @property {number} strike_ratio
 * @property {'european-call-sx5e'} id
 */

/**
 * @typedef {Object} EuropeanPutPayoff
 * @property {number} strike_ratio
 * @property {'european-put-sx5e'} id
 */

/**
 * @typedef {Object} ExerciseNotice
 * @property {'exercise_notice'} kind
 * @property {boolean} exercised
 */

/**
 * @typedef {Object} ExoticBacktestRequest
 * @property {string} tape_id
 * @property {Array<FrozenObject-Input>} receipts
 */

/**
 * @typedef {Object} ExoticBacktestResult
 * @property {1} [schema_version]
 * @property {'signed_point_in_time_replay'} [method]
 * @property {'supplied_cutoffs_only'} [coverage]
 * @property {'synthetic'} [market_quality]
 * @property {'EUR'} [currency]
 * @property {'confirmed_facts_only'} [cash_coverage]
 * @property {'historical_trade_and_cash_coverage_unavailable'} [performance_status]
 * @property {'rates'|'credit'} family
 * @property {string} tape_id
 * @property {string} tape_fingerprint
 * @property {string} engine_fingerprint
 * @property {string} position_id
 * @property {number} terms_version
 * @property {number} point_count
 * @property {(number|null)} confirmed_cash_within_tape_eur
 * @property {Array<ExoticReplayPoint>} points
 */

/**
 * @typedef {Object} ExoticBookedResponse
 * @property {Product-Output} product
 * @property {number} deal_id
 * @property {string} deal_reference
 */

/**
 * @typedef {Object} ExoticBookingRequest
 * @property {number} calculation_id
 * @property {number} expected_revision
 * @property {number} expected_terms_version
 * @property {string} command_key
 * @property {number} counterparty_id
 * @property {number} execution_price_eur
 * @property {string} trade_date
 * @property {string} value_date
 * @property {(number|null)} [ccr_netting_set_id]
 * @property {(string|null)} [documentation_reference]
 */

/**
 * @typedef {Object} ExoticCalibrationCall
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {ExoticMarketSource} market_source
 * @property {HullWhiteCalibrationRequest} calibration
 */

/**
 * @typedef {Object} ExoticCalibrationResponse
 * @property {HullWhiteCalibrationResult} result
 * @property {Object} receipt
 */

/**
 * @typedef {Object} ExoticContractProfileCall
 * @property {Object} receipt
 * @property {(string|null)} [flow_id]
 * @property {(Array<number>|null)} [points]
 */

/**
 * @typedef {Object} ExoticContractProfileResult
 * @property {1} [schema_version]
 * @property {'rates'|'credit'} family
 * @property {'EUR'} [currency]
 * @property {'undiscounted_signed_contractual_amount'} [measure]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} side
 * @property {Array<ContractProfileChoice>} choices
 * @property {ContractProfileChoice} selected
 * @property {Array<ContractProfilePoint>} points
 * @property {(number|null)} [acquired_x]
 * @property {(number|null)} [acquired_amount_eur]
 * @property {(number|null)} [minimum_x]
 * @property {(number|null)} [maximum_x]
 * @property {Array<string>} conditions
 */

/**
 * @typedef {Object} ExoticCreditScenario
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {ExoticMarketSource} market_source
 * @property {1} [schema_version]
 * @property {string} position_id
 * @property {number} [terms_version]
 * @property {'valuation_date_act365f'} [value_date_convention]
 * @property {(string|null)} [expected_engine_fingerprint]
 * @property {'credit'} family
 * @property {CreditMcRequest} credit
 * @property {(CreditCalendar|null)} [credit_calendar]
 */

/**
 * @typedef {Object} ExoticCreditScript
 * @property {'credit-exotic-payoff-v1'} profile
 * @property {(CreditScriptSource|null)} [coupon]
 * @property {(CreditScriptSource|null)} [default]
 */

/**
 * @typedef {Object} ExoticDealExplainRequest
 * @property {number} start_run_id
 * @property {number} end_run_id
 */

/**
 * @typedef {Object} ExoticDealMtm
 * @property {number} valuation_run_id
 * @property {number} deal_id
 * @property {number} contract_version
 * @property {string} cutoff
 * @property {'frozen_booking_roll'} [market_mode]
 * @property {string} market_source_id
 * @property {number} market_source_version
 * @property {string} market_origin
 * @property {string} context_fingerprint
 * @property {boolean} replay_compatible
 * @property {_MtmResult} result
 */

/**
 * @typedef {Object} ExoticDealMtmArchive
 * @property {number} valuation_run_id
 * @property {number} deal_id
 * @property {number} contract_version
 * @property {string} cutoff
 * @property {'frozen_booking_roll'} [market_mode]
 * @property {string} market_source_id
 * @property {number} market_source_version
 * @property {string} market_origin
 * @property {string} context_fingerprint
 * @property {boolean} replay_compatible
 * @property {_MtmResult} result
 * @property {_FrozenMtm} context
 */

/**
 * @typedef {Object} ExoticDealMtmRequest
 * @property {(string|null)} [cutoff]
 * @property {'frozen_booking_roll'} market_mode
 */

/**
 * @typedef {Object} ExoticDealReplay
 * @property {true} [matched]
 * @property {ExoticDealMtm} valuation
 */

/**
 * @typedef {Object} ExoticEmtPreview
 * @property {'emt'} [report]
 * @property {'desk_target_market_review'} [method]
 * @property {'INDICATIVE_NON_FINDATEX'} [status]
 * @property {string} position_id
 * @property {string} valuation_date
 * @property {'EUR'} [currency]
 * @property {Array<string>} features
 * @property {TargetMarketDecision} decision
 * @property {Array<string>} matters_to_review
 */

/**
 * @typedef {Object} ExoticKidPreview
 * @property {'kid'} [report]
 * @property {'indicative_discounted_payoff_distribution'} [method]
 * @property {'INDICATIVE_NON_PRIIPS'} [status]
 * @property {string} position_id
 * @property {string} valuation_date
 * @property {'EUR'} [currency]
 * @property {number} horizon_years
 * @property {number} independent_paths
 * @property {number} entry_cost_eur
 * @property {(number|null)} upfront_eur
 * @property {Array<IndicativePercentile>} percentiles
 * @property {Array<string>} [required_for_qualification]
 */

/**
 * @typedef {Object} ExoticMarketSource
 * @property {'synthetic'} [kind]
 * @property {string} source_id
 * @property {number} version
 * @property {string} available_at
 * @property {string} validated_at
 */

/**
 * @typedef {Object} ExoticMtfCall
 * @property {Object} receipt
 * @property {Array<number>} horizons_years
 * @property {number} [paths]
 */

/**
 * @typedef {Object} ExoticMtfHistogramBin
 * @property {number} low_eur
 * @property {number} high_eur
 * @property {number} count
 */

/**
 * @typedef {Object} ExoticMtfHorizon
 * @property {number} horizon_years
 * @property {number} mean_pv_eur
 * @property {number} standard_deviation_eur
 * @property {number} p05_pv_eur
 * @property {number} p50_pv_eur
 * @property {number} p95_pv_eur
 * @property {number} active_probability
 * @property {number} claim_probability
 * @property {number} settled_probability
 * @property {number} mean_cash_paid_eur
 * @property {(number|null)} quadrature_refinement_eur
 * @property {Array<ExoticMtfHistogramBin>} histogram
 */

/**
 * @typedef {Object} ExoticMtfResult
 * @property {1} [schema_version]
 * @property {'rates'|'credit'} family
 * @property {string} position_id
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {'EUR'} [unit]
 * @property {'conditional_hull_white_1f'|'conditional_independent_credit'} method
 * @property {number} seed
 * @property {number} paths
 * @property {Array<ExoticMtfHorizon>} horizons
 * @property {Array<string>} warnings
 */

/**
 * @typedef {Object} ExoticPaths
 * @property {'rates'|'credit'} family
 * @property {'hw_factor_bp'|'credit_default_count'} measure
 * @property {number} seed
 * @property {number} horizon_years
 * @property {number} path_count
 * @property {string} result_fingerprint
 * @property {Array<PreviewPath>} paths
 */

/**
 * @typedef {(ExoticRatesScenario|ExoticCreditScenario)} ExoticPriceBody
 */

/**
 * @typedef {Object} ExoticPriceResponse
 * @property {(RatesMCResult|CreditMcResult)} result
 * @property {Object} receipt
 */

/**
 * @typedef {Object} ExoticProductResponse
 * @property {Product-Output} product
 * @property {number} calculation_id
 * @property {Object} receipt
 * @property {(RatesMCResult|CreditMcResult)} result
 * @property {boolean} booking_eligible
 * @property {Array<string>} [booking_diagnostics]
 * @property {string} transaction_format
 */

/**
 * @typedef {Object} ExoticRatesScenario
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {ExoticMarketSource} market_source
 * @property {1} [schema_version]
 * @property {string} position_id
 * @property {number} [terms_version]
 * @property {'valuation_date_act365f'} [value_date_convention]
 * @property {(string|null)} [expected_engine_fingerprint]
 * @property {'rates'} family
 * @property {ExoticRatesTerms} terms
 * @property {HwMarket} market
 * @property {RatesMCSettings} settings
 * @property {(FrozenObject-Input|null)} [calibration_receipt]
 */

/**
 * @typedef {Object} ExoticRatesScript
 * @property {'rates-exotic-coupon-v1'} profile
 * @property {string} source
 * @property {FrozenObject-Input} [parameters]
 */

/**
 * @typedef {Object} ExoticRatesScriptMetadata
 * @property {string} flow_id
 * @property {'rates-exotic-coupon-v1'} [profile]
 * @property {string} source_hash
 * @property {'CMS_COUPON'|'CMS_SPREAD_COUPON'|'RANGE_COUPON'} event
 * @property {Array<string>} observables
 * @property {Array<RatesScriptParameter>} parameters
 * @property {string} label
 * @property {'fraction_of_nominal'} [output_unit]
 */

/**
 * @typedef {Object} ExoticRatesTerms
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} [side]
 * @property {Array<(FixedCashflow|RateCoupon|RangeAccrualCoupon)>} cashflows
 * @property {Array<RateExercise>} [exercises]
 * @property {(RatesContractDates|null)} [contract_dates]
 */

/**
 * @typedef {Object} ExoticReplayPayment
 * @property {ExplainCash} confirmation
 * @property {string} recognized_at
 * @property {string} first_supplied_at
 * @property {boolean} within_tape
 */

/**
 * @typedef {Object} ExoticReplayPoint
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {string} request_fingerprint
 * @property {string} result_fingerprint
 * @property {ExoticMarketSource} market_source
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {(number|null)} dirty_pv_eur
 * @property {(number|null)} clean_pv_eur
 * @property {(Array<*>|null)} pv_interval_95_eur
 * @property {number} pricing_independent_samples
 * @property {number} available_fixings
 * @property {Array<ExoticReplayPayment>} [payments_newly_supplied]
 */

/**
 * @typedef {Object} ExoticReportResponse
 * @property {(ExoticKidPreview|ExoticEmtPreview)} report
 * @property {string} pricing_fingerprint
 * @property {Object} receipt
 */

/**
 * @typedef {Object} ExoticTerms-Input
 * @property {2} schema_version
 * @property {'native'|'scripted'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {string} effective_date
 * @property {string} maturity_date
 * @property {'EXOTIC_RATES'|'EXOTIC_CREDIT'} instrument_type
 * @property {string} time_origin
 * @property {'ACT/365F'} [clock]
 * @property {FrozenObject-Input} contract
 * @property {Array<string>} [reference_entities]
 */

/**
 * @typedef {Object} ExoticTerms-Output
 * @property {2} schema_version
 * @property {'native'|'scripted'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {string} effective_date
 * @property {string} maturity_date
 * @property {'EXOTIC_RATES'|'EXOTIC_CREDIT'} instrument_type
 * @property {string} time_origin
 * @property {'ACT/365F'} [clock]
 * @property {FrozenObject-Output} contract
 * @property {Array<string>} [reference_entities]
 */

/**
 * @typedef {Object} ExplainCash
 * @property {string} flow_id
 * @property {string} fact_id
 * @property {number} version
 * @property {number} amount_eur
 * @property {string} effect_date
 * @property {string} available_at
 * @property {string} validated_at
 * @property {(string|null)} [paid_at]
 */

/**
 * @typedef {Object} ExplainDifferenceInterval
 * @property {number} independent_units
 * @property {number} standard_error_eur
 * @property {number} half_width_95_eur
 * @property {number} low_95_eur
 * @property {number} high_95_eur
 * @property {boolean} resolved
 */

/**
 * @typedef {Object} ExplainEffect
 * @property {'time_state'|'ois'|'projection_basis'|'credit_quotes'|'calibration_recovery'|'funding'|'volatility'|'dependence'} factor
 * @property {number} delta_eur
 * @property {number} from_dirty_pv_eur
 * @property {number} to_dirty_pv_eur
 * @property {(ExplainDifferenceInterval|null)} [interval]
 * @property {boolean} [credit_rebootstrap]
 */

/**
 * @typedef {Object} ExplainPayment
 * @property {ExplainCash} confirmation
 * @property {string} recognized_at
 * @property {number} signed_eur
 */

/**
 * @typedef {Object} FRNPriceResult
 * @property {1} [schema_version]
 * @property {'eur-rates-deterministic-v1'} [engine_version]
 * @property {'native'|'scripted'} payoff_mode
 * @property {'deterministic_reference'|'deterministic_scenario'} qualification
 * @property {'synthetic'} [market_quality]
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} position_side
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {(number|null)} product_id
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} context_fingerprint
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_fingerprint
 * @property {RatesMeasure} measure
 * @property {RatesSensitivities} sensitivities
 * @property {Array<RatesPriceFlow>} flows
 * @property {number} detached_pv_eur
 * @property {number} economic_pv_eur
 * @property {number} realized_cash_eur
 * @property {number} cash_on_value_date_eur
 * @property {number} cum_value_eur
 * @property {'FRN'} [instrument_type]
 * @property {'long'|'short'} perspective
 * @property {number} funding_spread_bps
 * @property {number} clean_price_per_100
 * @property {number} dirty_pv_eur
 * @property {number} clean_pv_eur
 * @property {number} accrued_eur
 * @property {number} coupon_pv_eur
 * @property {number} principal_pv_eur
 */

/**
 * @typedef {Object} FRNTerms-Input
 * @property {2} schema_version
 * @property {'native'|'scripted'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {(string|null)} [effective_date]
 * @property {(string|null)} [maturity_date]
 * @property {(RatesScriptTerms-Input|null)} [rates_script]
 * @property {EuriborLegTerms} floating_leg
 * @property {'FRN'} instrument_type
 * @property {number} redemption_fraction
 * @property {(string|null)} [issuer_reference]
 * @property {(string|null)} [security_id]
 */

/**
 * @typedef {Object} FRNTerms-Output
 * @property {2} schema_version
 * @property {'native'|'scripted'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {(string|null)} [effective_date]
 * @property {(string|null)} [maturity_date]
 * @property {(RatesScriptTerms-Output|null)} [rates_script]
 * @property {EuriborLegTerms} floating_leg
 * @property {'FRN'} instrument_type
 * @property {number} redemption_fraction
 * @property {(string|null)} [issuer_reference]
 * @property {(string|null)} [security_id]
 */

/**
 * @typedef {Object} FactDecision
 * @property {string} command_key
 * @property {'validate'|'reject'} decision
 * @property {string} reason
 */

/**
 * @typedef {Object} FactLedger
 * @property {number} deal_id
 * @property {number} contract_version
 * @property {string} schedule_fingerprint
 * @property {string} cutoff
 * @property {Array<FactRow>} eligible
 * @property {Array<FactRow>} pending
 * @property {Array<string>} limitations
 * @property {boolean} can_propose
 * @property {boolean} can_decide
 * @property {Array<CreditFactTarget>} [credit_targets]
 * @property {(Array<TemplateEventState>|null)} [contract_events]
 * @property {(Array<FactRow>|null)} [history]
 */

/**
 * @typedef {Object} FactProposal
 * @property {string} command_key
 * @property {number} expected_contract_version
 * @property {string} schedule_fingerprint
 * @property {string} event_id
 * @property {string} observed_at
 * @property {string} available_at
 * @property {string} source_reference
 * @property {string} source_fingerprint
 * @property {(RateFixing|ExerciseNotice|backend__app__services__exotic_product_lifecycle__PaymentConfirmation|CreditDefault|CreditRecovery|CreditSettlement)} fact
 */

/**
 * @typedef {Object} FactRow
 * @property {number} id
 * @property {string} event_id
 * @property {string} event_kind
 * @property {string} event_date
 * @property {string} observed_at
 * @property {string} available_at
 * @property {string} source_reference
 * @property {string} source_fingerprint
 * @property {(RateFixing|ExerciseNotice|PaymentConfirmation-Output|CreditDefault|CreditRecovery|CreditSettlement)} fact
 * @property {number} proposed_by
 * @property {string} proposed_at
 * @property {'pending'|'validated'|'rejected'} status
 * @property {(number|null)} [validated_by]
 * @property {(string|null)} [validated_at]
 * @property {(number|null)} [decided_by]
 * @property {(string|null)} [decided_at]
 * @property {(string|null)} [decision_reason]
 * @property {boolean} [can_decide]
 */

/**
 * @typedef {Object} FixedCashflow
 * @property {'fixed'} [kind]
 * @property {string} flow_id
 * @property {number} payment
 * @property {number} amount_eur
 * @property {boolean} [is_coupon]
 */

/**
 * @typedef {Object} FixedLegTerms
 * @property {string} calendar
 * @property {BusinessDayConvention} business_day_convention
 * @property {number} frequency_months
 * @property {number} payment_lag_business_days
 * @property {'30E/360'} day_count
 * @property {(number|null)} coupon_rate
 */

/**
 * @typedef {Object} FixedSwapPeriod
 * @property {number} payment
 * @property {number} year_fraction
 */

/**
 * @typedef {Object} ForwardPeriod
 * @property {'forward'} [kind]
 * @property {number} start
 * @property {number} end
 * @property {number} year_fraction
 */

/**
 * An immutable copy of a parser/domain JSON object.
 *
 * Only the encoded text is held internally. Every public projection is a
 * fresh tree, so nested calendar edits cannot change a received product.
 * This is used for existing versioned domain payloads, not arbitrary fields
 * added to Product by consumers.
 * @typedef {string} FrozenObject-Input
 */

/**
 * @typedef {Object} FrozenObject-Output
 */

/**
 * @typedef {Object} GeneratedSchedule
 * @property {boolean} first_is_observation
 * @property {Array<string>} main_dates
 * @property {Array<string>} dates
 * @property {Array<string>} raw_dates
 * @property {Array<string>} payment_dates
 * @property {Array<number>} year_fractions
 */

/**
 * 2D price heatmap over two script PARAM ranges (stored units).
 * @typedef {Object} GridRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {string} param_x
 * @property {number} x_min
 * @property {number} x_max
 * @property {number} [x_steps]
 * @property {string} param_y
 * @property {number} y_min
 * @property {number} y_max
 * @property {number} [y_steps]
 * @property {number} [N]
 */

/**
 * @typedef {Object} HestonFit
 * @property {(number|null)} [vanilla_limit_bp]
 * @property {('atm'|'atm_digital'|'atm_smile'|null)} [mode]
 */

/**
 * Closes per ticker on common dates, or an error. The provenance of the
 * history (provider, price type, storage, gaps) follows the source.
 * @typedef {Object} HistoricalPrices
 * @property {(Array<string>|null)} [dates]
 * @property {(Object<string, Array<(number|null)>>|null)} [prices]
 * @property {(string|null)} [error]
 */

/**
 * @typedef {Object} HullWhiteCalibrationRequest
 * @property {HwCurve} discount
 * @property {HwCurve} projection
 * @property {number} mean_reversion
 * @property {number} [volatility_upper_bound]
 * @property {string} dataset_id
 * @property {'synthetic'} [quality]
 * @property {Array<SwaptionCalibrationPoint>} quotes
 */

/**
 * @typedef {Object} HullWhiteCalibrationResult
 * @property {1} [schema_version]
 * @property {'eur-hw1f-synthetic-physical-swaption-v1'} [engine_version]
 * @property {'fixed_mean_reversion_weighted_pv'} [method]
 * @property {'synthetic'} [quality]
 * @property {'decimal_per_sqrt_year'} [volatility_unit]
 * @property {'ACT/365F'} [time_basis]
 * @property {'EUR'} [currency]
 * @property {string} dataset_id
 * @property {string} request_fingerprint
 * @property {HwMarket} market
 * @property {number} volatility_upper_bound
 * @property {('lower'|'upper'|null)} volatility_at_bound
 * @property {number} calibration_rmse_eur_per_100
 * @property {(number|null)} validation_rmse_eur_per_100
 * @property {Array<SwaptionCalibrationResidual>} residuals
 */

/**
 * @typedef {Object} HwCurve
 * @property {Array<HwCurvePillar>} pillars
 */

/**
 * @typedef {Object} HwCurvePillar
 * @property {number} time
 * @property {number} factor
 */

/**
 * @typedef {Object} HwMarket
 * @property {HwCurve} discount
 * @property {HwCurve} projection
 * @property {number} mean_reversion
 * @property {number} volatility
 * @property {number} [funding_bps]
 */

/**
 * @typedef {Object} IRSPriceResult
 * @property {1} [schema_version]
 * @property {'eur-rates-deterministic-v1'} [engine_version]
 * @property {'native'|'scripted'} payoff_mode
 * @property {'deterministic_reference'|'deterministic_scenario'} qualification
 * @property {'synthetic'} [market_quality]
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} position_side
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {(number|null)} product_id
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} context_fingerprint
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_fingerprint
 * @property {RatesMeasure} measure
 * @property {RatesSensitivities} sensitivities
 * @property {Array<RatesPriceFlow>} flows
 * @property {number} detached_pv_eur
 * @property {number} economic_pv_eur
 * @property {number} realized_cash_eur
 * @property {number} cash_on_value_date_eur
 * @property {number} cum_value_eur
 * @property {'IRS'} [instrument_type]
 * @property {'receive_fixed'|'pay_fixed'} perspective
 * @property {number} net_pv_eur
 * @property {number} fixed_pv_eur
 * @property {number} floating_pv_eur
 * @property {number} fixed_coupon_rate
 * @property {(number|null)} par_rate
 * @property {(number|null)} fixed_annuity_eur
 */

/**
 * @typedef {Object} IRSTerms-Input
 * @property {2} schema_version
 * @property {'native'|'scripted'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {(string|null)} [effective_date]
 * @property {(string|null)} [maturity_date]
 * @property {(RatesScriptTerms-Input|null)} [rates_script]
 * @property {EuriborLegTerms} floating_leg
 * @property {'IRS'} instrument_type
 * @property {FixedLegTerms} fixed_leg
 * @property {(string|null)} [collateral_reference]
 */

/**
 * @typedef {Object} IRSTerms-Output
 * @property {2} schema_version
 * @property {'native'|'scripted'} payoff_mode
 * @property {string} template_id
 * @property {number} template_version
 * @property {'EUR'} currency
 * @property {(string|null)} [effective_date]
 * @property {(string|null)} [maturity_date]
 * @property {(RatesScriptTerms-Output|null)} [rates_script]
 * @property {EuriborLegTerms} floating_leg
 * @property {'IRS'} instrument_type
 * @property {FixedLegTerms} fixed_leg
 * @property {(string|null)} [collateral_reference]
 */

/**
 * La même valorisation, mais à l'envers : on donne le prix, on cherche le
 * spread émetteur qui le reproduit.
 * @typedef {Object} ImpliedFundingRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [N]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {boolean} [compute_greeks]
 * @property {Array<string>} [selected_greeks]
 * @property {string} strike_date
 * @property {string} value_date
 * @property {string} maturity_date
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {string} [settlement_ccy]
 * @property {Object<string, number>} [strike_levels]
 * @property {(number|null)} [deal_id]
 * @property {(number|null)} [deal_contract_version]
 * @property {(VariantOverrides|null)} [variant]
 * @property {number} target_price
 * @property {number} [lo]
 * @property {number} [hi]
 * @property {number} [tol]
 * @property {number} [max_iter]
 */

/**
 * The replay of past closes finds the product already recalled.
 * @typedef {Object} InLifeEarlyRecall
 * @property {true} early_recall
 * @property {string} message
 * @property {(number|null)} [T_actual]
 * @property {string} valuation_date
 */

/**
 * api/inlife.price_in_life: the residual price and what produced it.
 * @typedef {Object} InLifePrice
 * @property {number} price
 * @property {Object} valuation_context
 * @property {(Object|null)} [frozen_calendar]
 * @property {number} T_elapsed
 * @property {number} steps_per_year
 * @property {(Object|null)} [surface_context]
 * @property {(Object|null)} [lsv_calibration]
 * @property {*} [lsv_frozen_leverage]
 * @property {(Object|null)} [lsv_limits]
 * @property {(Object|null)} [time_axis]
 * @property {(string|null)} [barrier_monitoring]
 * @property {(string|null)} [barrier_monitoring_note]
 * @property {*} [barrier_monitoring_details]
 * @property {(string|null)} [grid_notice]
 * @property {*} [local_vol_wings]
 * @property {Array<number>} ic95
 * @property {number} median
 * @property {number} var5
 * @property {number} prob_gt100
 * @property {Array<number>} payoffs
 * @property {Object} calculation_budget
 * @property {number} elapsed_ms
 * @property {(Object|null)} [greeks]
 * @property {number} n_paths
 * @property {number} t_max_effective
 * @property {Object} flux_table
 * @property {(Object|null)} [schedule]
 * @property {(number|null)} [n_eff]
 * @property {(number|null)} [fugit]
 * @property {string} valuation_date
 * @property {boolean} in_life
 * @property {boolean} pre_strike
 * @property {*} [variant_state_check]
 * @property {Object} pricing_receipt
 * @property {Object} past
 */

/**
 * @typedef {Object} InLifePricingRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [N]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {boolean} [compute_greeks]
 * @property {Array<string>} [selected_greeks]
 * @property {string} strike_date
 * @property {string} value_date
 * @property {string} maturity_date
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {string} [settlement_ccy]
 * @property {Object<string, number>} [strike_levels]
 * @property {(number|null)} [deal_id]
 * @property {(number|null)} [deal_contract_version]
 * @property {(VariantOverrides|null)} [variant]
 */

/**
 * @typedef {Object} IndicativePercentile
 * @property {1|10|50|90} percentile
 * @property {number} pv_eur
 * @property {(number|null)} net_present_difference_eur
 */

/**
 * Raw archive evidence and the scenario requested from it.
 * @typedef {Object} IsdaMarket
 * @property {'isda'} [kind]
 * @property {'historical_isda_benchmark'} policy
 * @property {1} fixture_version
 * @property {'isda-eur-estr-20210426'} benchmark_id
 * @property {_Provenance} provenance
 * @property {_BenchmarkContract} contract_terms
 * @property {_CdsConventions} cds_conventions
 * @property {_CdsChronology} cds_chronology
 * @property {_OisQuotes} ois_quotes
 * @property {_ScenarioSource} scenario_source
 * @property {string} scenario_id
 * @property {Array<_ArchivedScenario>} scenarios
 * @property {_OracleTolerances} comparison_tolerances
 */

/**
 * One converter scenario with its input quote and OIS source evidence.
 * @typedef {Object} IsdaMarketSelection
 * @property {'isda'} [kind]
 * @property {'historical_isda_benchmark'} policy
 * @property {1} fixture_version
 * @property {'isda-eur-estr-20210426'} benchmark_id
 * @property {_Provenance} provenance
 * @property {_BenchmarkContract} contract_terms
 * @property {_CdsConventions} cds_conventions
 * @property {_CdsChronology} cds_chronology
 * @property {_OisQuotes} ois_quotes
 * @property {_ScenarioSource} scenario_source
 * @property {_ScenarioInput} scenario
 * @property {'ready_for_curve_construction_and_conversion'} [status]
 */

/**
 * @typedef {Object} KidIndicativeCall
 * @property {'kid'} report
 * @property {Object} receipt
 * @property {(number|null)} [upfront_eur]
 * @property {number} [entry_cost_eur]
 */

/**
 * @typedef {Object} LeftWingAdjustment
 * @property {Object} surface
 * @property {(number|null)} [achieved]
 * @property {(string|null)} [reason]
 * @property {boolean} changed
 */

/**
 * @typedef {Object} LeftWingRequest
 * @property {VolatilitySurfaceParams} surface
 * @property {number} expiry
 * @property {number} strike
 * @property {number} target
 * @property {number} horizon
 * @property {number} rate
 * @property {number} dividend
 */

/**
 * @typedef {Object} LoginOptions
 * @property {boolean} admin_workbench
 * @property {boolean} development_admin_enabled
 * @property {(string|null)} [platform_url]
 * @property {boolean} registration_enabled
 */

/**
 * @typedef {Object} LongBatch
 * @property {string} scenario_id
 * @property {string} version
 * @property {string} run_id
 * @property {string} plan_fingerprint
 * @property {string} expected_engine_fingerprint
 * @property {number} number
 */

/**
 * @typedef {Object} MtfComparisonRequest
 * @property {MtfRequest} a
 * @property {MtfRequest} b
 */

/**
 * Explication détaillée de quelques scénarios à UNE date de l'éventail MTF.
 *
 * n_outer / n_inner / n_dates / seed doivent reprendre ceux du run à expliquer :
 * ils fixent les tirages (le rang de la date indexe le RNG interne), donc c'est
 * ce qui garantit que le mark du panneau est exactement celui du graphique.
 * scenario_ids sont des indices dans les tableaux `pvs` / `alive` de la réponse
 * /api/mtf — le client sélectionne lui-même ses quantiles, ce qui évite de
 * recalculer tout l'éventail pour en expliquer cinq trajectoires.
 * @typedef {Object} MtfDrilldownRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {(Array<number>|null)} [mtm_dates]
 * @property {(string|null)} [context_fingerprint]
 * @property {(string|null)} [lsv_qualification]
 * @property {number} main_price
 * @property {(number|null)} [reference_paths]
 * @property {boolean} [gbm_atm_curve]
 * @property {boolean} [indicative_heston]
 * @property {number} t
 * @property {Array<number>} scenario_ids
 * @property {Array<string>} [labels]
 * @property {number} [n_outer]
 * @property {number} [n_inner]
 * @property {number} [n_dates]
 */

/**
 * Mark-to-Future — nested Monte Carlo. main_price is the t=0 fair price
 * (% of notional, from a prior /price call), used as the P(MTM >= P0) threshold.
 * @typedef {Object} MtfRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {(Array<number>|null)} [mtm_dates]
 * @property {number} main_price
 * @property {(number|null)} [reference_paths]
 * @property {boolean} [gbm_atm_curve]
 * @property {boolean} [indicative_heston]
 * @property {number} [n_outer]
 * @property {number} [n_inner]
 * @property {number} [n_dates]
 */

/**
 * Manual per-underlying override in display units.
 * @typedef {Object} MtmOverrideUL
 * @property {(number|null)} [sigma]
 * @property {(number|null)} [q]
 */

/**
 * @typedef {Object} MtmRequest
 * @property {(52|104|208|null)} [steps_per_year]
 * @property {'none'|'realized'} [recalibrate]
 * @property {(Object<string, MtmOverrideUL>|null)} [overrides]
 * @property {(number|null)} [r]
 * @property {number} [window_days]
 * @property {(string|null)} [valuation_date]
 * @property {(Array<Array<number>>|null)} [funding_curve]
 * @property {(number|null)} [funding_spread]
 * @property {(string|null)} [funding_source_reference]
 */

/**
 * @typedef {Object} NativeBookingPreview
 * @property {boolean} supported
 * @property {Array<string>} diagnostics
 * @property {string} trade_date
 * @property {string} value_date
 * @property {string} effective_date
 * @property {string} maturity_date
 * @property {(string|null)} protection_start_date
 * @property {(number|null)} fair_value_eur
 * @property {'EUR'} [currency]
 * @property {'NOTE'|'OTC'} transaction_format
 */

/**
 * @typedef {Object} NativeCompareArchives
 * @property {'archive'} mode
 * @property {'rates'|'credit'} family
 * @property {number} product_id
 * @property {number} start_calculation_id
 * @property {number} end_calculation_id
 */

/**
 * @typedef {Object} NativeCompareReceipts
 * @property {Object} start_receipt
 * @property {Object} end_receipt
 * @property {'receipts'} mode
 * @property {'rates'|'credit'} family
 */

/**
 * @typedef {Object} NativeContextPage
 * @property {Array<NativeContextReference>} items
 * @property {number} limit
 * @property {number} offset
 * @property {boolean} has_more
 */

/**
 * @typedef {Object} NativeContextReference
 * @property {number} context_id
 * @property {number} terms_version
 * @property {string} valuation_date
 * @property {string} fingerprint
 * @property {'ready_for_pricing'|'ready_for_curve_construction_and_conversion'} readiness
 */

/**
 * @typedef {Object} NativeContextRequest
 * @property {string} command_key
 * @property {number} terms_version
 * @property {string} valuation_date
 * @property {(string|null)} [value_date]
 * @property {string} cutoff
 * @property {(RatesMarket|IsdaMarket)} market
 */

/**
 * @typedef {Object} NativeContextResult
 * @property {number} context_id
 * @property {NativeValuationContext} context
 */

/**
 * @typedef {Object} NativeCreditAssumptions
 * @property {(number|null)} [pricing_recovery_fraction]
 * @property {number} [funding_bps]
 */

/**
 * @typedef {Object} NativeEmtCall
 * @property {'rates'|'credit'} family
 * @property {(Object|null)} [receipt]
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [calculation_id]
 * @property {'emt'} report
 * @property {TargetMarketDecision} decision
 */

/**
 * @typedef {Object} NativeEmtPreview
 * @property {1} [schema_version]
 * @property {'FRN'|'IRS'|'CDS'|'CLN'} instrument_type
 * @property {'rates'|'credit'} family
 * @property {(number|null)} product_id
 * @property {(string|null)} product_reference
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} context_fingerprint
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {(string|null)} maturity_date
 * @property {(string|null)} effective_date
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} side
 * @property {NativeReportMeasure} measure
 * @property {(number|null)} economic_pv_eur
 * @property {'synthetic'|'published_historical_benchmark'} market_quality
 * @property {('alive'|'recovery_pending'|'settlement_pending'|'settled'|null)} position_state
 * @property {'native'|'scripted'} payoff_mode
 * @property {Array<string>} features
 * @property {'emt'} [report]
 * @property {'desk_target_market_review'} [method]
 * @property {'INDICATIVE_NON_FINDATEX'} [status]
 * @property {TargetMarketDecision} decision
 * @property {Array<string>} matters_to_review
 * @property {Array<string>} [required_for_qualification]
 */

/**
 * @typedef {Object} NativeKidCall
 * @property {'rates'|'credit'} family
 * @property {(Object|null)} [receipt]
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [calculation_id]
 * @property {'kid'} report
 * @property {(number|null)} [upfront_eur]
 * @property {(number|null)} [entry_cost_eur]
 */

/**
 * @typedef {Object} NativeKidPreview
 * @property {1} [schema_version]
 * @property {'FRN'|'IRS'|'CDS'|'CLN'} instrument_type
 * @property {'rates'|'credit'} family
 * @property {(number|null)} product_id
 * @property {(string|null)} product_reference
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} context_fingerprint
 * @property {string} valuation_date
 * @property {string} cutoff
 * @property {(string|null)} maturity_date
 * @property {(string|null)} effective_date
 * @property {'EUR'} [currency]
 * @property {number} nominal_eur
 * @property {'BUY'|'SELL'} side
 * @property {NativeReportMeasure} measure
 * @property {(number|null)} economic_pv_eur
 * @property {'synthetic'|'published_historical_benchmark'} market_quality
 * @property {('alive'|'recovery_pending'|'settlement_pending'|'settled'|null)} position_state
 * @property {'native'|'scripted'} payoff_mode
 * @property {Array<string>} features
 * @property {'kid'} [report]
 * @property {'deterministic_contract_summary'} [method]
 * @property {'INDICATIVE_NON_PRIIPS'} [status]
 * @property {false} [scenarios_available]
 * @property {(number|null)} upfront_eur
 * @property {(number|null)} entry_cost_eur
 * @property {Array<string>} [required_for_qualification]
 */

/**
 * @typedef {Object} NativeReportMeasure
 * @property {'frn_clean_price'|'irs_net_pv'|'cds_clean_price'|'cln_clean_price'|'credit_pv'} kind
 * @property {'EUR'|'per_100_notional'} unit
 * @property {(number|null)} value
 */

/**
 * @typedef {Object} NativeReportResponse
 * @property {(NativeKidPreview|NativeEmtPreview)} report
 * @property {string} pricing_fingerprint
 * @property {Object} receipt
 */

/**
 * @typedef {Object} NativeSchedule
 * @property {1} [schema_version]
 * @property {string} resolver_version
 * @property {'FRN'|'IRS'|'CDS'|'CLN'|'EXOTIC_RATES'|'EXOTIC_CREDIT'} instrument_type
 * @property {string} terms_fingerprint
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [terms_version]
 * @property {Array<ScheduleCalendarVersion>} calendar_versions
 * @property {Array<ScheduleLeg>} legs
 * @property {string} fingerprint
 */

/**
 * @typedef {Object} NativeSchedulePreview
 * @property {Object} terms
 */

/**
 * @typedef {Object} NativeTemplateMtm
 * @property {((FRNPriceResult|IRSPriceResult)|CreditResult)} result
 * @property {(NativeValuationContext|CreditContext)} context
 * @property {(number|null)} economic_dirty_pv_eur
 * @property {number} valuation_run_id
 * @property {number} deal_id
 * @property {number} product_id
 * @property {number} terms_version
 * @property {number} product_revision
 * @property {number} contract_version
 * @property {string} schedule_fingerprint
 * @property {string} cutoff
 * @property {string} valuation_date
 * @property {string} created_at
 * @property {('A'|'B'|'C'|'INITIAL-DATED'|'ISDA-50'|'ISDA-100'|'ISDA-150'|'SURVIVAL-PAR'|'SURVIVAL-UPFRONT'|'JULY-BEFORE'|'JULY-PENDING'|'JULY-DUE'|'JULY-PAID'|'JULY-ZERO')} case
 * @property {Array<FactRow>} facts
 * @property {boolean} replay_compatible
 * @property {string} [market_quality]
 * @property {string} [archive_kind]
 */

/**
 * @typedef {Object} NativeTemplateMtmRequest
 * @property {number} expected_contract_version
 * @property {('A'|'B'|'C'|'INITIAL-DATED'|'ISDA-50'|'ISDA-100'|'ISDA-150'|'SURVIVAL-PAR'|'SURVIVAL-UPFRONT'|'JULY-BEFORE'|'JULY-PENDING'|'JULY-DUE'|'JULY-PAID'|'JULY-ZERO')} case
 * @property {(string|null)} [cutoff]
 * @property {NativeCreditAssumptions} [assumptions]
 */

/**
 * @typedef {Object} NativeTemplateReplay
 * @property {boolean} [matched]
 * @property {NativeTemplateMtm} valuation
 */

/**
 * @typedef {Object} NativeValuationContext
 * @property {1} [schema_version]
 * @property {(number|null)} product_id
 * @property {(number|null)} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {'FRN'|'IRS'|'CDS'} instrument_type
 * @property {'EUR'} currency
 * @property {number} nominal
 * @property {'BUY'|'SELL'} side
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {'Europe/Paris'} [cutoff_timezone]
 * @property {'ready_for_pricing'|'ready_for_curve_construction_and_conversion'} readiness
 * @property {(RatesMarketSelection|IsdaMarketSelection)} market
 * @property {string} fingerprint
 */

/**
 * @typedef {Object} NormalSwaptionQuote
 * @property {'normal'} [kind]
 * @property {number} volatility
 */

/**
 * @typedef {Object} PVSwaptionQuote
 * @property {'pv'} [kind]
 * @property {number} pv_eur
 */

/**
 * @typedef {Object} ParseRequest
 * @property {string} script
 */

/**
 * @typedef {Object} ParseResponse
 * @property {boolean} ok
 * @property {(string|null)} [underlying]
 * @property {(string|null)} [initial_fixing]
 * @property {Array<Object>} params
 * @property {Array<Object>} [constats]
 * @property {number} events_count
 * @property {boolean} [has_stop]
 * @property {boolean} [has_maturity_event]
 * @property {Array<number>} [at_dates]
 * @property {Array<Object>} [monitors]
 * @property {(string|null)} [errors]
 */

/**
 * @typedef {Object} PathsRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {number} [N_stat]
 * @property {number} [N_display]
 */

/**
 * @typedef {Object} PaymentConfirmation-Output
 * @property {'payment_confirmed'} kind
 * @property {number} amount_eur
 */

/**
 * @typedef {Object} PreparationProof
 * @property {1} [schema_version]
 * @property {number} owner_user_id
 * @property {string} prepared_fingerprint
 * @property {string} server_signature
 */

/**
 * @typedef {Object} PreparedResearch
 * @property {RatesCreditPrepared-Output} millesime
 * @property {PreparationProof} preparation_proof
 */

/**
 * @typedef {Object} PreviewPath
 * @property {number} path
 * @property {(boolean|null)} [triggered]
 * @property {Array<PreviewPoint>} points
 */

/**
 * @typedef {Object} PreviewPoint
 * @property {number} time
 * @property {number} value
 */

/**
 * State of an interactive pricing job (core/compute/interactive.Job.snapshot).
 * @typedef {Object} PricingJob
 * @property {string} job_id
 * @property {string} kind
 * @property {'queued'|'running'|'done'|'failed'|'cancelled'|'timeout'|'abandoned'} status
 * @property {(boolean|null)} [continue_in_background]
 * @property {(number|null)} [queue_position]
 * @property {(number|null)} [queued_ms]
 * @property {(string|null)} [phase]
 * @property {(Object|null)} [scenario_progress]
 * @property {number} elapsed_ms
 * @property {*} [result]
 * @property {(number|null)} [status_code]
 * @property {*} [detail]
 */

/**
 * @typedef {Object} PricingRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [N]
 * @property {number} [seed]
 * @property {string} [model]
 * @property {boolean} [antithetic]
 * @property {Object} [user_params]
 * @property {boolean} [compute_greeks]
 * @property {Array<string>} [selected_greeks]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [maturity_date]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 */

/**
 * @typedef {Object} PricingResponse
 * @property {52|104|208} [steps_per_year]
 * @property {(Object|null)} [time_axis]
 * @property {number} price
 * @property {Array<number>} ic95
 * @property {number} median
 * @property {number} var5
 * @property {number} prob_gt100
 * @property {Array<number>} payoffs
 * @property {Object} flux_table
 * @property {Object} greeks
 * @property {number} elapsed_ms
 * @property {number} n_paths
 * @property {number} n_eff
 * @property {string} [status]
 * @property {(string|null)} [errors]
 * @property {number} [t_max_effective]
 * @property {(number|null)} [fugit]
 * @property {(Array<Object>|null)} [constatation_windows]
 * @property {(Object|null)} [schedule]
 * @property {(Object|null)} [calculation_budget]
 * @property {(Object|null)} [pricing_receipt]
 * @property {(Object|null)} [corr_repair]
 * @property {string} [barrier_monitoring]
 * @property {(string|null)} [barrier_monitoring_note]
 * @property {(Object|null)} [barrier_monitoring_details]
 * @property {(string|null)} [grid_notice]
 * @property {(Array<Object>|null)} [local_vol_wings]
 * @property {(Object|null)} [surface_context]
 * @property {(Object|null)} [lsv_calibration]
 * @property {(boolean|null)} [lsv_frozen_leverage]
 * @property {(Array<Object>|null)} [lsv_limits]
 */

/**
 * @typedef {Object} ProbaRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {number} [N]
 */

/**
 * @typedef {Object} Product-Input
 * @property {1} [schema_version]
 * @property {(number|null)} [product_id]
 * @property {(string|null)} [reference]
 * @property {string} [name]
 * @property {number} [revision]
 * @property {number} [terms_version]
 * @property {(number|null)} [origin_product_id]
 * @property {'native'|'demo'|'uat'|'imported'} [data_origin]
 * @property {boolean} [listed]
 * @property {boolean} [archived]
 * @property {(ProductTerms-Input|(FRNTerms-Input|IRSTerms-Input|CDSTerms|CLNTerms|ExoticTerms-Input))} terms
 * @property {TradeIntent} [intent]
 * @property {CommercialContext} [commercial]
 * @property {Array<FrozenObject-Input>} [indicatives]
 * @property {Array<FrozenObject-Input>} [rfqs]
 * @property {(FrozenObject-Input|null)} [execution]
 * @property {(FrozenObject-Input|null)} [lifecycle]
 * @property {Array<FrozenObject-Input>} [documents]
 * @property {Array<CalculationRef>} [calculations]
 * @property {(NativeSchedule|null)} [native_schedule]
 */

/**
 * @typedef {Object} Product-Output
 * @property {1} [schema_version]
 * @property {(number|null)} [product_id]
 * @property {(string|null)} [reference]
 * @property {string} [name]
 * @property {number} [revision]
 * @property {number} [terms_version]
 * @property {(number|null)} [origin_product_id]
 * @property {'native'|'demo'|'uat'|'imported'} [data_origin]
 * @property {boolean} [listed]
 * @property {boolean} [archived]
 * @property {(ProductTerms-Output|(FRNTerms-Output|IRSTerms-Output|CDSTerms|CLNTerms|ExoticTerms-Output))} terms
 * @property {TradeIntent} [intent]
 * @property {CommercialContext} [commercial]
 * @property {Array<FrozenObject-Output>} [indicatives]
 * @property {Array<FrozenObject-Output>} [rfqs]
 * @property {(FrozenObject-Output|null)} [execution]
 * @property {(FrozenObject-Output|null)} [lifecycle]
 * @property {Array<FrozenObject-Output>} [documents]
 * @property {Array<CalculationRef>} [calculations]
 * @property {(NativeSchedule|null)} [native_schedule]
 */

/**
 * @typedef {Object} ProductTerms-Input
 * @property {1} [schema_version]
 * @property {string} script
 * @property {Array<ContractParameter>} [parameters]
 * @property {Array<UnderlyingIdentity>} [underlyings]
 * @property {FrozenObject-Input} [constats]
 * @property {(number|null)} [T]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [maturity_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(FrozenObject-Input|null)} [schedule]
 * @property {(FrozenObject-Input|null)} [resolved_events]
 * @property {(string|null)} [schedule_error]
 */

/**
 * @typedef {Object} ProductTerms-Output
 * @property {1} [schema_version]
 * @property {string} script
 * @property {Array<ContractParameter>} [parameters]
 * @property {Array<UnderlyingIdentity>} [underlyings]
 * @property {FrozenObject-Output} [constats]
 * @property {(number|null)} [T]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [maturity_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(FrozenObject-Output|null)} [schedule]
 * @property {(FrozenObject-Output|null)} [resolved_events]
 * @property {(string|null)} [schedule_error]
 */

/**
 * @typedef {Object} ProfileRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 */

/**
 * @typedef {Object} RangeAccrualCoupon
 * @property {'range_accrual'} [kind]
 * @property {string} flow_id
 * @property {number} payment
 * @property {Array<RangeObservation>} observations
 * @property {number} year_fraction
 * @property {number} annual_rate
 * @property {number} lower
 * @property {number} upper
 * @property {boolean} [lower_inclusive]
 * @property {boolean} [upper_inclusive]
 * @property {(ExoticRatesScript|null)} [payscript]
 */

/**
 * @typedef {Object} RangeObservation
 * @property {number} time
 * @property {(ForwardPeriod|SwapRate)} index
 * @property {number} weight
 * @property {(number|null)} [realized_rate]
 */

/**
 * @typedef {Object} RateCoupon
 * @property {'rate'} [kind]
 * @property {string} flow_id
 * @property {number} fixing
 * @property {number} payment
 * @property {(ForwardPeriod|SwapRate)} index
 * @property {((ForwardPeriod|SwapRate)|null)} [spread_index]
 * @property {number} year_fraction
 * @property {number} [gearing]
 * @property {number} [margin]
 * @property {'linear'|'caplet'|'floorlet'} [payoff]
 * @property {(number|null)} [strike]
 * @property {(number|null)} [floor]
 * @property {(number|null)} [cap]
 * @property {(number|null)} [realized_rate]
 * @property {(ExoticRatesScript|null)} [payscript]
 */

/**
 * @typedef {Object} RateExercise
 * @property {string} exercise_id
 * @property {number} decision
 * @property {number} settlement
 * @property {number} redemption_eur
 * @property {'issuer'|'holder'} owner
 * @property {'before'|'after'} coupon_priority
 */

/**
 * @typedef {Object} RateFixing
 * @property {'rate_fixing'} kind
 * @property {number} rate_fraction
 */

/**
 * @typedef {Object} RatesAccrualPeriod
 * @property {string} flow_id
 * @property {string} start_date
 * @property {string} end_date
 */

/**
 * @typedef {Object} RatesCalculationResponse
 * @property {(FRNPriceResult|IRSPriceResult)} result
 * @property {NativeValuationContext} context
 * @property {(Object|null)} [script]
 * @property {Array<string>} [warnings]
 * @property {Object} receipt
 * @property {number} calculation_id
 */

/**
 * @typedef {Object} RatesContractDates
 * @property {string} time_origin
 * @property {string} start_date
 * @property {string} end_date
 * @property {Array<RatesAccrualPeriod>} [accrual_periods]
 */

/**
 * @typedef {Object} RatesCreditFlow
 * @property {string} flow_id
 * @property {'coupon'|'principal'|'default_settlement'|'expected_default_redemption'} kind
 * @property {'projected'|'fixed'|'expected'|'pending'|'due'|'past_due'|'paid'} state
 * @property {(number|null)} amount_per_100
 * @property {(number|null)} pv_per_100
 * @property {(string|null)} scheduled_date
 * @property {(string|null)} [effect_date]
 * @property {(string|null)} [available_at]
 * @property {(string|null)} [validated_at]
 * @property {(string|null)} [paid_date]
 * @property {(string|null)} [fact_id]
 * @property {(number|null)} [version]
 */

/**
 * @typedef {Object} RatesCreditPrepared-Input
 * @property {1} [schema_version]
 * @property {string} millesime_id
 * @property {number} [terms_version]
 * @property {(FRNTerms-Input|CLNTerms)} terms
 * @property {TradeIntent} intent
 * @property {(number|null)} [product_id]
 * @property {(string|null)} [product_reference]
 * @property {NativeSchedule} native_schedule
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} fingerprint
 */

/**
 * @typedef {Object} RatesCreditPrepared-Output
 * @property {1} [schema_version]
 * @property {string} millesime_id
 * @property {number} [terms_version]
 * @property {(FRNTerms-Output|CLNTerms)} terms
 * @property {TradeIntent} intent
 * @property {(number|null)} [product_id]
 * @property {(string|null)} [product_reference]
 * @property {NativeSchedule} native_schedule
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} fingerprint
 */

/**
 * @typedef {Object} RatesCreditResult-Input
 * @property {1} [schema_version]
 * @property {string} job_id
 * @property {string} millesime_id
 * @property {'issue'|'mtm'|'lifecycle'} operation
 * @property {'FRN'|'CLN'} instrument_type
 * @property {(number|null)} product_id
 * @property {(string|null)} product_reference
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {'EUR_per_100'} [unit]
 * @property {'EUR'} [currency]
 * @property {number} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} prepared_fingerprint
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_fingerprint
 * @property {string} request_fingerprint
 * @property {string} engine_version
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {(number|null)} clean_per_100
 * @property {(number|null)} dirty_per_100
 * @property {(number|null)} accrued_per_100
 * @property {number} residual_pv_per_100
 * @property {(number|null)} receivable_pv_per_100
 * @property {Array<RatesCreditFlow>} flows
 * @property {Array<FrozenObject-Input>} [events]
 * @property {FrozenObject-Input} effective_market
 */

/**
 * @typedef {Object} RatesCreditResult-Output
 * @property {1} [schema_version]
 * @property {string} job_id
 * @property {string} millesime_id
 * @property {'issue'|'mtm'|'lifecycle'} operation
 * @property {'FRN'|'CLN'} instrument_type
 * @property {(number|null)} product_id
 * @property {(string|null)} product_reference
 * @property {string} valuation_date
 * @property {string} value_date
 * @property {string} cutoff
 * @property {'EUR_per_100'} [unit]
 * @property {'EUR'} [currency]
 * @property {number} terms_version
 * @property {string} terms_fingerprint
 * @property {string} schedule_fingerprint
 * @property {string} prepared_fingerprint
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_fingerprint
 * @property {string} request_fingerprint
 * @property {string} engine_version
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {(number|null)} clean_per_100
 * @property {(number|null)} dirty_per_100
 * @property {(number|null)} accrued_per_100
 * @property {number} residual_pv_per_100
 * @property {(number|null)} receivable_pv_per_100
 * @property {Array<RatesCreditFlow>} flows
 * @property {Array<FrozenObject-Output>} [events]
 * @property {FrozenObject-Output} effective_market
 */

/**
 * @typedef {Object} RatesCurve
 * @property {number} version
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {string} curve_id
 * @property {'discount'|'projection'} role
 * @property {string} currency
 * @property {string} index
 * @property {(string|null)} [tenor]
 * @property {string} anchor_date
 * @property {Array<CurvePillar>} pillars
 * @property {'ACT/365F'} [day_count]
 * @property {'log_linear_factor'} [interpolation]
 * @property {false} [extrapolation]
 * @property {(RatesCurveOverride|null)} [override]
 * @property {(string|null)} [ingested_at]
 */

/**
 * @typedef {Object} RatesCurveOverride
 * @property {string} override_id
 * @property {Array<CurvePillar>} pillars
 * @property {string} reason
 * @property {string} author
 * @property {string} approved_at
 */

/**
 * @typedef {Object} RatesExercisePolicy
 * @property {string} exercise_id
 * @property {number} decision
 * @property {number} settlement
 * @property {'issuer'|'holder'} owner
 * @property {'before'|'after'} coupon_priority
 * @property {'centered_ou_power_plus_fixed_control'} [basis]
 * @property {number} state_scale
 * @property {Array<number>} coefficients
 */

/**
 * @typedef {Object} RatesFlowSelection
 * @property {string} flow_id
 * @property {string} leg_id
 * @property {(string|null)} [period_id]
 * @property {string} payment_date
 * @property {'future'|'due_open'|'paid'} state
 * @property {('projected'|'fixed'|null)} [fixing_state]
 * @property {(string|null)} [fixing_id]
 * @property {(number|null)} [fixing_version]
 * @property {(string|null)} [payment_fact_id]
 * @property {(number|null)} [payment_version]
 */

/**
 * @typedef {Object} RatesMCFlow
 * @property {string} flow_id
 * @property {'fixed'|'rate'|'range_accrual'|'exercise'} kind
 * @property {number} payment
 * @property {number} mean_amount_eur
 * @property {number} pv_eur
 * @property {number} paid_probability
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [payment_event_id]
 * @property {('coupon'|'principal'|'exercise'|null)} [payment_role]
 * @property {('projected'|'fixed'|'due'|'contingent'|null)} [state]
 * @property {(number|null)} [amount_eur]
 * @property {(string|null)} [accrual_start_date]
 * @property {(string|null)} [accrual_end_date]
 */

/**
 * @typedef {Object} RatesMCResult
 * @property {number} pv_eur
 * @property {number} standard_error_eur
 * @property {Array<*>} ci95_eur
 * @property {'eur-rates-hw1f-exact-v1'} [engine_version]
 * @property {'ois_money_market'} [measure]
 * @property {'EUR'} [unit]
 * @property {'EUR'} [currency]
 * @property {number} pv_per_100
 * @property {string} draw_fingerprint
 * @property {'numpy-pcg64-normal-event-major-v1'} [generator]
 * @property {Array<number>} event_times
 * @property {number} paths
 * @property {number} independent_paths
 * @property {number} seed
 * @property {boolean} antithetic
 * @property {(number|null)} training_paths
 * @property {Array<RatesMCFlow>} flows
 * @property {Array<RatesExercisePolicy>} exercise_policy
 * @property {Array<ExoticRatesScriptMetadata>} [payscript_metadata]
 */

/**
 * @typedef {Object} RatesMCSettings
 * @property {number} paths
 * @property {number} seed
 * @property {boolean} [antithetic]
 * @property {(number|null)} [training_paths]
 * @property {number} [regression_degree]
 */

/**
 * @typedef {Object} RatesMarket
 * @property {'rates'} [kind]
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_date
 * @property {RatesCurve} discount
 * @property {RatesCurve} projection
 * @property {Array<EuriborFixing>} [fixings]
 * @property {Array<backend__app__core__product__rates_market__PaymentConfirmation>} [payments]
 * @property {number} frn_funding_bps
 */

/**
 * @typedef {Object} RatesMarketSelection
 * @property {'rates'} [kind]
 * @property {string} market_id
 * @property {number} market_version
 * @property {string} market_fingerprint
 * @property {'eur-rates-synthetic-v1'} [policy_version]
 * @property {string} valuation_date
 * @property {string} cutoff_utc
 * @property {string} settlement_date
 * @property {SelectedRatesCurve} discount
 * @property {SelectedRatesCurve} projection
 * @property {number} frn_funding_bps
 * @property {Array<SelectedEuriborFixing>} fixings
 * @property {Array<SelectedPaymentConfirmation>} payments
 * @property {Array<RatesFlowSelection>} flows
 * @property {Array<string>} discount_dates
 * @property {Array<string>} projection_dates
 * @property {('face_at_valuation_date'|null)} [overdue_treatment]
 */

/**
 * @typedef {Object} RatesMeasure
 * @property {'frn_clean_price'|'irs_net_pv'} kind
 * @property {'per_100_notional'|'EUR'} unit
 * @property {number} value
 */

/**
 * @typedef {Object} RatesPriceFlow
 * @property {string} flow_id
 * @property {string} leg_id
 * @property {'floating_coupon'|'fixed_coupon'|'principal'} kind
 * @property {(string|null)} [period_id]
 * @property {(number|null)} [rank]
 * @property {string} payment_date
 * @property {(string|null)} [accrual_start]
 * @property {(string|null)} [accrual_end]
 * @property {(number|null)} [accrual_fraction]
 * @property {('ACT/360'|'30E/360'|null)} [day_count]
 * @property {(number|null)} [day_count_days]
 * @property {(string|null)} [fixing_date]
 * @property {('projected'|'fixed'|null)} [fixing_state]
 * @property {('projected'|'fixing'|'contractual'|null)} [rate_origin]
 * @property {(number|null)} [rate]
 * @property {(number|null)} [margin_bps]
 * @property {'future'|'due_open'|'paid'} state
 * @property {'attached'|'detached'|'cash'} bucket
 * @property {number} amount_eur
 * @property {number} pv_eur
 * @property {(number|null)} [discount_factor]
 * @property {(string|null)} [fixing_id]
 * @property {(number|null)} [fixing_version]
 * @property {(string|null)} [payment_fact_id]
 * @property {(number|null)} [payment_version]
 * @property {(string|null)} [paid_date]
 * @property {(string|null)} [label]
 */

/**
 * @typedef {Object} RatesPriceRequest
 * @property {('A'|'B'|'C'|null)} [case]
 * @property {(number|null)} [context_id]
 * @property {((FRNTerms-Input|IRSTerms-Input)|null)} [terms]
 * @property {(TradeIntent|null)} [intent]
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [expected_revision]
 * @property {(number|null)} [expected_terms_version]
 */

/**
 * @typedef {Object} RatesPriceResponse
 * @property {(FRNPriceResult|IRSPriceResult)} result
 * @property {NativeValuationContext} context
 * @property {(Object|null)} [script]
 * @property {Array<string>} [warnings]
 * @property {Object} receipt
 */

/**
 * @typedef {Object} RatesRetentionRequest
 * @property {string} command_key
 * @property {number} expected_revision
 * @property {Object} receipt
 */

/**
 * @typedef {Object} RatesRetentionResponse
 * @property {number} calculation_id
 * @property {Product-Output} product
 */

/**
 * @typedef {Object} RatesScriptParameter
 * @property {string} name
 * @property {number} value
 * @property {'decimal_fraction'|'scalar'} unit
 */

/**
 * @typedef {Object} RatesScriptTerms-Input
 * @property {'rates-deterministic-v1'} profile
 * @property {string} source
 * @property {FrozenObject-Input} [parameters]
 */

/**
 * @typedef {Object} RatesScriptTerms-Output
 * @property {'rates-deterministic-v1'} profile
 * @property {string} source
 * @property {FrozenObject-Output} [parameters]
 */

/**
 * @typedef {Object} RatesSensitivities
 * @property {1} [bump_bp]
 * @property {number} discount_eur
 * @property {number} projection_eur
 */

/**
 * @typedef {Object} RatesSource
 * @property {'synthetic'|'observed'|'indicative'|'deal_lifecycle'} kind
 * @property {string} provider
 * @property {string} reference
 */

/**
 * Realized volatility, dividends and correlation at a date, or an error.
 * The history's provenance fields are carried over as they come.
 * @typedef {Object} RealizedMarket
 * @property {(Array<string>|null)} [tickers]
 * @property {(Object<string, number>|null)} [vols]
 * @property {(Object<string, number>|null)} [div_yields]
 * @property {(Object|null)} [dividend_profiles]
 * @property {(Array<string>|null)} [missing_dividends]
 * @property {(Object<string, Object<string, number>>|null)} [corr]
 * @property {(string|null)} [period]
 * @property {(number|null)} [window_days]
 * @property {(number|null)} [n_obs]
 * @property {(string|null)} [requested_asof]
 * @property {(Object|null)} [estimator]
 * @property {(string|null)} [error]
 */

/**
 * @typedef {Object} ReplayRequest
 * @property {Object} receipt
 */

/**
 * @typedef {Object} ReplayResponse
 * @property {true} matched
 * @property {string} result_fingerprint
 * @property {(RatesMCResult|CreditMcResult)} result
 */

/**
 * @typedef {Object} ResearchBatch
 * @property {string} run_id
 * @property {string} request_key
 * @property {string} [label]
 * @property {number} [max_workers]
 * @property {(string|null)} [expected_engine_fingerprint]
 * @property {Array<ResearchJob>} jobs
 */

/**
 * @typedef {Object} ResearchBatchTicket
 * @property {number} id
 * @property {'queued'|'running'|'completed'|'completed_with_failures'|'failed'|'cancelled'} status
 * @property {number} total_jobs
 * @property {string} request_key
 * @property {string} results_path
 * @property {string} run_id
 * @property {'research_rates_credit_issue'|'research_rates_credit_mtm'} kind
 */

/**
 * @typedef {Object} ResearchJob
 * @property {1} [schema_version]
 * @property {string} job_id
 * @property {RatesCreditPrepared-Input} millesime
 * @property {string} valuation_date
 * @property {(string|null)} [value_date]
 * @property {string} cutoff
 * @property {(RatesMarket|ClnResearchMarket)} market
 * @property {PreparationProof} preparation_proof
 */

/**
 * @typedef {Object} ResearchLifecycle
 * @property {string} run_id
 * @property {ResearchJob} job
 * @property {(string|null)} [expected_engine_fingerprint]
 */

/**
 * @typedef {Object} ResearchPrepare
 * @property {string} millesime_id
 * @property {(number|null)} [terms_version]
 * @property {((FRNTerms-Input|CLNTerms)|null)} [terms]
 * @property {(TradeIntent|null)} [intent]
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [expected_revision]
 * @property {(string|null)} [expected_engine_fingerprint]
 */

/**
 * @typedef {Object} ResearchReceipt
 * @property {1} [schema_version]
 * @property {number} owner_user_id
 * @property {string} run_id
 * @property {string} job_id
 * @property {string} millesime_id
 * @property {'issue'|'mtm'|'lifecycle'} operation
 * @property {string} engine_version
 * @property {string} engine_fingerprint
 * @property {string} prepared_fingerprint
 * @property {string} job_fingerprint
 * @property {string} request_fingerprint
 * @property {string} result_fingerprint
 * @property {string} server_signature
 */

/**
 * @typedef {Object} ResearchReceiptRequest
 * @property {RatesCreditResult-Input} result
 * @property {ResearchReceipt} receipt
 * @property {ResearchJob} job
 */

/**
 * @typedef {Object} ResearchReplay
 * @property {true} [valid]
 * @property {string} run_id
 * @property {string} job_id
 * @property {string} result_fingerprint
 * @property {true} [matched]
 * @property {RatesCreditResult-Output} result
 */

/**
 * @typedef {Object} ResearchResult
 * @property {RatesCreditResult-Output} result
 * @property {ResearchReceipt} receipt
 */

/**
 * @typedef {Object} ResearchVerification
 * @property {true} [valid]
 * @property {string} run_id
 * @property {string} job_id
 * @property {string} result_fingerprint
 */

/**
 * @typedef {Object} ResidualFlow
 * @property {string} flow_id
 * @property {string} payment_event_id
 * @property {string} payment_date
 * @property {'projected'|'receivable'|'due'|'overdue'|'paid'} state
 * @property {number} amount_eur
 * @property {number} pv_eur
 * @property {Array<number>} [fixing_fact_ids]
 * @property {(number|null)} [payment_fact_id]
 */

/**
 * @typedef {Object} ResolvedBusinessDay
 * @property {string} date
 * @property {string} source
 * @property {boolean} moved
 * @property {string} payment_date
 */

/**
 * @typedef {Object} RetainExoticPrice
 * @property {string} [name]
 * @property {string} command_key
 * @property {Object} receipt
 */

/**
 * @typedef {Object} RetainNativeReport
 * @property {number} product_id
 * @property {number} calculation_id
 * @property {number} expected_revision
 * @property {string} command_key
 * @property {Object} receipt
 */

/**
 * @typedef {Object} RetainReportCall
 * @property {number} product_id
 * @property {number} calculation_id
 * @property {number} expected_revision
 * @property {string} command_key
 * @property {Object} receipt
 */

/**
 * @typedef {Object} RetainedNativeReport
 * @property {Product-Output} product
 * @property {number} document_id
 */

/**
 * @typedef {Object} RetainedReport
 * @property {Product-Output} product
 * @property {number} document_id
 */

/**
 * Stress grid — price under combined spot x vol shocks (market data, not
 * script PARAMs). spot_shocks are multiplicative fractions (e.g. -0.10 = -10%
 * spot), vol_shocks are additive fractions (e.g. 0.05 = +5pp vol).
 * @typedef {Object} ScenarioRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {Array<number>} [spot_shocks]
 * @property {Array<number>} [vol_shocks]
 * @property {number} [N]
 */

/**
 * @typedef {Object} ScheduleCalendarVersion
 * @property {string} calendar_id
 * @property {string} version
 */

/**
 * @typedef {Object} ScheduleEvent
 * @property {string} event_id
 * @property {'principal'|'initial_settlement'|'step_in'|'protection_end'|'default_settlement'|'cashflow'|'observation'|'exercise'|'exercise_settlement'|'accrual_start'|'accrual_end'} kind
 * @property {(string|null)} [date]
 * @property {(string|null)} [flow_id]
 * @property {(number|null)} [accrued_days]
 * @property {(number|null)} [model_time_years]
 * @property {('exact'|'nearest_calendar_day'|null)} [date_projection]
 */

/**
 * @typedef {Object} ScheduleLeg
 * @property {string} leg_id
 * @property {'floating_coupon'|'fixed_coupon'|'principal'|'premium'|'protection'|'initial_settlement'|'exotic_contract'} kind
 * @property {(string|null)} [calendar]
 * @property {(BusinessDayConvention|null)} [business_day_convention]
 * @property {(string|null)} [fixing_calendar]
 * @property {(number|null)} [fixing_lag_business_days]
 * @property {(number|null)} [payment_lag_business_days]
 * @property {(number|null)} [step_in_lag_calendar_days]
 * @property {(string|null)} [roll_rule]
 * @property {Array<SchedulePeriod>} [periods]
 * @property {Array<ScheduleEvent>} [events]
 */

/**
 * @typedef {Object} SchedulePeriod
 * @property {string} period_id
 * @property {number} rank
 * @property {string} unadjusted_start
 * @property {string} unadjusted_end
 * @property {string} accrual_start
 * @property {string} accrual_end
 * @property {'ACT/360'|'30E/360'} day_count
 * @property {number} day_count_days
 * @property {360} [day_count_denominator]
 * @property {(string|null)} [fixing_date]
 * @property {string} payment_date
 * @property {string} flow_id
 * @property {(string|null)} [projection_start]
 * @property {(string|null)} [projection_end]
 * @property {(string|null)} [credit_observation_date]
 */

/**
 * @typedef {Object} SchedulePreparation
 * @property {'ready'|'incomplete'|'not_prepared'} status
 * @property {(NativeSchedule|null)} [schedule]
 * @property {Array<string>} [diagnostics]
 */

/**
 * CONSTAT()/CONSTAT()() calendar generation — "expert mode", independent
 * of any script. Dates are ISO strings (YYYY-MM-DD); frequency/sub_frequency
 * are tenor strings (e.g. "3M", "1W", "1Y", "1D").
 * @typedef {Object} ScheduleRequest
 * @property {(Array<string>|null)} [observation_calendars]
 * @property {(string|null)} [observation_join]
 * @property {(Array<string>|null)} [settlement_calendars]
 * @property {(string|null)} [settlement_join]
 * @property {(string|null)} [start_date]
 * @property {(string|null)} [first_observation_date]
 * @property {string} end_date
 * @property {(string|null)} [roll_date]
 * @property {string} frequency
 * @property {string} [stub]
 * @property {(string|null)} [sub_frequency]
 * @property {(string|null)} [currency]
 * @property {number} [settlement_lag]
 * @property {string} [convention]
 */

/**
 * @typedef {Object} ScheduledObservation
 * @property {string} theoretical_date
 * @property {string} observation_date
 * @property {string} payment_date
 * @property {'none'|'market_closed'} adjustment
 */

/**
 * @typedef {Object} SelectedEuriborFixing
 * @property {number} version
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'validated'|'indicative'} status
 * @property {string} fixing_id
 * @property {string} observation_date
 * @property {string} currency
 * @property {string} index
 * @property {string} tenor
 * @property {number} rate
 * @property {'decimal_fraction'} [rate_unit]
 * @property {(string|null)} [supersedes]
 */

/**
 * @typedef {Object} SelectedPaymentConfirmation
 * @property {number} version
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'validated'|'indicative'} status
 * @property {string} fact_id
 * @property {string} schedule_fingerprint
 * @property {string} flow_id
 * @property {string} effect_date
 * @property {number} amount_eur
 */

/**
 * @typedef {Object} SelectedRatesCurve
 * @property {number} version
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {string} curve_id
 * @property {'discount'|'projection'} role
 * @property {string} currency
 * @property {string} index
 * @property {(string|null)} [tenor]
 * @property {string} anchor_date
 * @property {Array<CurvePillar>} pillars
 * @property {'ACT/365F'} [day_count]
 * @property {'log_linear_factor'} [interpolation]
 * @property {false} [extrapolation]
 * @property {(RatesCurveOverride|null)} [override]
 */

/**
 * @typedef {Object} ShiftedBlackSwaptionQuote
 * @property {'shifted_lognormal'} [kind]
 * @property {number} volatility
 * @property {number} shift
 */

/**
 * calibrate_surface's result, plus its signed evidence.
 * @typedef {Object} SmileCalibration
 * @property {Object} dossier
 * @property {Object} calibration_evidence
 */

/**
 * Solve for the script PARAM value that hits a target price (bisection).
 * target_price/lo/hi are in the PARAM's stored units (fraction for % params).
 * @typedef {Object} SolverRequest
 * @property {52|104|208} [steps_per_year]
 * @property {string} script
 * @property {Array<UnderlyingParams>} underlyings
 * @property {Array<Array<number>>} corr_matrix
 * @property {number} [r]
 * @property {number} [T]
 * @property {number} [seed]
 * @property {boolean} [antithetic]
 * @property {string} [model]
 * @property {Object} [user_params]
 * @property {Array<Array<number>>} [yield_curve]
 * @property {number} [sigma_r]
 * @property {number} [a_r]
 * @property {string} [barrier_monitoring]
 * @property {Object} [constats]
 * @property {(Object|null)} [frozen_schedule]
 * @property {(string|null)} [anchor]
 * @property {(string|null)} [settlement_ccy]
 * @property {(VariantOverrides|null)} [variant]
 * @property {(string|null)} [strike_date]
 * @property {(string|null)} [value_date]
 * @property {(string|null)} [payment_date]
 * @property {(string|null)} [valuation_date]
 * @property {(string|null)} [maturity_date]
 * @property {Array<Array<number>>} [funding_curve]
 * @property {number} [funding_spread]
 * @property {string} param_name
 * @property {number} target_price
 * @property {number} lo
 * @property {number} hi
 * @property {number} [N]
 * @property {number} [tol]
 * @property {number} [param_tol]
 * @property {number} [max_iter]
 */

/**
 * @typedef {Object} SummaryResponse
 * @property {string} resume
 * @property {string} result_fingerprint
 */

/**
 * @typedef {Object} SummarySource
 * @property {'monte_carlo'|'native'} [pricing_mode]
 * @property {('rates'|'credit'|null)} [family]
 * @property {(Object|null)} [receipt]
 * @property {(number|null)} [product_id]
 * @property {(number|null)} [calculation_id]
 */

/**
 * @typedef {Object} SurfaceRequest
 * @property {VolatilitySurfaceParams} surface
 */

/**
 * @typedef {Object} SurvivalCurve
 * @property {Array<number>} maturities
 * @property {Array<number>} hazards
 */

/**
 * @typedef {Object} SurvivalPillar
 * @property {number} maturity_years
 * @property {number} source_quote
 * @property {'bp'|'fraction'} source_unit
 * @property {'par_spread'|'clean_upfront'|'quoted_spread'} source_kind
 * @property {number} normalized_coupon_bps
 * @property {number} normalized_upfront_fraction
 * @property {number} hazard_rate
 * @property {number} survival
 * @property {number} reprice_error_eur
 */

/**
 * @typedef {Object} SwapRate
 * @property {'swap'} [kind]
 * @property {Array<FixedSwapPeriod>} fixed_periods
 * @property {Array<ForwardPeriod>} floating_periods
 */

/**
 * @typedef {Object} SwaptionCalibrationPoint
 * @property {string} quote_id
 * @property {number} expiry
 * @property {SwapRate} swap
 * @property {'payer'|'receiver'} side
 * @property {'physical'} [settlement]
 * @property {number} strike
 * @property {number} nominal_eur
 * @property {'calibration'|'validation'} role
 * @property {number} [weight]
 * @property {(NormalSwaptionQuote|ShiftedBlackSwaptionQuote|PVSwaptionQuote)} quote
 */

/**
 * @typedef {Object} SwaptionCalibrationResidual
 * @property {string} quote_id
 * @property {'calibration'|'validation'} role
 * @property {(NormalSwaptionQuote|ShiftedBlackSwaptionQuote|PVSwaptionQuote)} quote
 * @property {'physical'} [settlement]
 * @property {'payer'|'receiver'} side
 * @property {number} expiry
 * @property {number} underlier_start
 * @property {number} underlier_maturity
 * @property {number} strike
 * @property {number} nominal_eur
 * @property {number} weight
 * @property {number} forward_swap_rate
 * @property {number} annuity_per_eur
 * @property {number} market_pv_eur
 * @property {number} model_pv_eur
 * @property {number} residual_eur
 * @property {number} residual_eur_per_100
 */

/**
 * @typedef {Object} SyntheticCreditSelection
 * @property {string} default_id
 * @property {(SyntheticDefaultFact|null)} [default]
 * @property {(SyntheticRecoveryFact|null)} [recovery]
 * @property {(SyntheticSettlementFact|null)} [settlement]
 */

/**
 * @typedef {Object} SyntheticDefaultFact
 * @property {'synthetic_credit_recipe'} [source]
 * @property {string} default_id
 * @property {string} fact_id
 * @property {number} version
 * @property {string} effect_date
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'default'} [kind]
 */

/**
 * @typedef {Object} SyntheticRecoveryFact
 * @property {'synthetic_credit_recipe'} [source]
 * @property {string} default_id
 * @property {string} fact_id
 * @property {number} version
 * @property {string} effect_date
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'recovery_final'} [kind]
 * @property {number} recovery_fraction
 */

/**
 * @typedef {Object} SyntheticSettlementFact
 * @property {'synthetic_credit_recipe'} [source]
 * @property {string} default_id
 * @property {string} fact_id
 * @property {number} version
 * @property {string} effect_date
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'settlement_confirmed'} [kind]
 * @property {(number|null)} [default_version]
 * @property {(number|null)} [recovery_version]
 */

/**
 * @typedef {Object} TargetMarketDecision
 * @property {'retail'|'professional'|'eligible_counterparty'} client_type
 * @property {'advice'|'management'|'execution_only'} channel
 * @property {'informed'|'advanced'} experience
 * @property {number} max_loss_fraction
 * @property {'medium'|'high'|'very_high'} tolerance
 * @property {'income'|'growth'|'hedging'|'diversification'} objective
 * @property {number} horizon_years
 * @property {string} negative_market
 */

/**
 * @typedef {Object} TemplateEventState
 * @property {string} event_id
 * @property {'observation'|'cashflow'|'principal'|'initial_settlement'|'credit_settlement'} kind
 * @property {string} date
 * @property {(string|null)} flow_id
 * @property {(string|null)} leg_id
 * @property {(string|null)} [accrual_start]
 * @property {(string|null)} [accrual_end]
 * @property {(string|null)} [credit_observation_date]
 * @property {(number|null)} [expected_amount_eur]
 * @property {(number|null)} [paid_amount_eur]
 * @property {(number|null)} [fixing_rate_fraction]
 * @property {'scheduled'|'fixing_pending'|'fixed'|'due'|'paid'|'cancelled'} state
 * @property {('rate_fixing'|'payment_confirmed'|null)} [fact_kind]
 */

/**
 * @typedef {Object} TradeIntent
 * @property {(number|null)} [nominal]
 * @property {'BUY'|'SELL'} [side]
 * @property {(number|null)} [counterparty_id]
 * @property {string} [counterparty_name]
 * @property {string} [product_type]
 * @property {string} [transaction_format]
 * @property {string} [instrument_family]
 * @property {string} [payoff_family]
 * @property {string} [payoff_description]
 * @property {string} [documentation_reference]
 */

/**
 * A relationship's version and its terms (api/trading.RelationshipTerms).
 * @typedef {Object} TradingRelationshipRow
 * @property {number} id
 * @property {number} version
 * @property {number} counterparty_id
 * @property {string} reference
 * @property {'PENDING'|'ACTIVE'|'SUSPENDED'|'EXPIRED'} status
 * @property {string} effective_date
 * @property {(string|null)} [expiry_date]
 * @property {string} currency
 * @property {boolean} note_distribution_allowed
 * @property {boolean} otc_allowed
 * @property {string} documentation_reference
 * @property {number} gross_notional_limit
 * @property {(number|null)} [master_agreement_id]
 * @property {(number|null)} [csa_id]
 * @property {boolean} csa_required
 * @property {'DVP'|'FREE_OF_PAYMENT'} settlement
 * @property {string} notes
 */

/**
 * @typedef {Object} UnderlyingGroup
 * @property {string} group
 * @property {Array<UnderlyingItem>} items
 */

/**
 * @typedef {Object} UnderlyingIdentity
 * @property {string} name
 * @property {string} [ticker]
 * @property {string} ccy
 * @property {('quanto'|'compo'|null)} [fx_mode]
 */

/**
 * @typedef {Object} UnderlyingItem
 * @property {string} ticker
 * @property {string} label
 * @property {string} ccy
 * @property {string} asset_class
 */

/**
 * @typedef {Object} UnderlyingParams
 * @property {string} [name]
 * @property {string} [ticker]
 * @property {string} [ccy]
 * @property {(number|null)} [spot0]
 * @property {number} [sigma]
 * @property {number} [q]
 * @property {Array<Array<number>>} [dividend_curve]
 * @property {number} [dividend_decay]
 * @property {number} [sigma_fx]
 * @property {number} [rho_sfx]
 * @property {number} [ccyh]
 * @property {('quanto'|'compo'|null)} [fx_mode]
 * @property {(number|null)} [r_ccy]
 * @property {Array<Array<number>>} [ccy_curve]
 * @property {number} [v0]
 * @property {number} [kappa]
 * @property {number} [theta]
 * @property {number} [xi]
 * @property {number} [rho_h]
 * @property {number} [rho_rS]
 * @property {number} [vol_corr_share]
 * @property {number} [alpha]
 * @property {number} [beta]
 * @property {number} [rho]
 * @property {number} [nu]
 * @property {number} [skew]
 * @property {number} [curvature]
 * @property {(VolatilitySurfaceParams|null)} [vol_surface]
 * @property {string} [asset_class]
 * @property {string} [smile_parameter_mode]
 * @property {(Object|null)} [calibration_evidence]
 * @property {(Object|null)} [market_data]
 */

/**
 * @typedef {Object} ValidatedSurface
 * @property {Object} surface
 * @property {Object} certificate
 */

/**
 * @typedef {Object} ValuationExplain
 * @property {'native-economic-dirty-v1'} [method]
 * @property {'attributed'|'observed'|'pending'} status
 * @property {(string|null)} [reason_code]
 * @property {(string|null)} [reason]
 * @property {string} roll_convention
 * @property {(string|number)} start_archive_id
 * @property {(string|number)} end_archive_id
 * @property {string} start_cutoff
 * @property {string} end_cutoff
 * @property {'forward'|'reverse'} direction
 * @property {'none'|'frozen'|'reoptimized'} exercise_policy
 * @property {(number|null)} from_dirty_pv_eur
 * @property {(number|null)} to_dirty_pv_eur
 * @property {(number|null)} observed_dirty_change_eur
 * @property {(number|null)} [cash_contractual_eur]
 * @property {(number|null)} [contractual_pnl_eur]
 * @property {(number|null)} [clean_change_eur]
 * @property {(number|null)} [accrued_change_eur]
 * @property {Array<ExplainPayment>} [cash]
 * @property {Array<ExplainEffect>} [effects]
 * @property {(number|null)} [residual_eur]
 * @property {(number|null)} [start_replay_error_eur]
 * @property {(number|null)} [end_replay_error_eur]
 * @property {(ExplainDifferenceInterval|null)} [interval]
 */

/**
 * Les termes d'un avenant — ce qui remplace le parent à partir d'aujourd'hui.
 *
 * Déclaré ici plutôt que dans l'API pour que le prix ET les analytiques
 * puissent le porter : une variante que seul le prix connaîtrait ferait
 * décrire au profil de payoff et aux probabilités le produit d'ORIGINE, sous
 * un prix d'avenant. C'est précisément l'écart qu'on a passé la session à
 * fermer partout ailleurs.
 * @typedef {Object} VariantOverrides
 * @property {(string|null)} [script]
 * @property {(Object|null)} [user_params]
 * @property {(Object|null)} [constats]
 * @property {string} [mode]
 */

/**
 * @typedef {Object} VolatilitySurfaceParams
 * @property {number} [version]
 * @property {string} [profile]
 * @property {string} [mode]
 * @property {number} rho
 * @property {number} eta
 * @property {number} [shape_scale]
 * @property {number} [max_expiry]
 * @property {Array<Array<number>>} atm_nodes
 * @property {(Array<Array<*>>|null)} [wing_nodes]
 * @property {('flat'|'contango'|'backwardation'|'hump'|'custom'|null)} [atm_scenario]
 */

/**
 * @typedef {Object} _ArchivedScenario
 * @property {string} id
 * @property {string} source_cells
 * @property {_ConversionInputs} market_inputs
 * @property {_WorkbookOracle} workbook_results
 */

/**
 * @typedef {Object} _BenchmarkContract
 * @property {'CDS_SINGLE_NAME'} instrument
 * @property {'EUR'} currency
 * @property {'PROTECTION_BUYER'} position
 * @property {100} coupon_bp
 * @property {10000000} notional_eur
 * @property {_NotionalEvidence} notional_evidence
 */

/**
 * @typedef {Object} _CdsChronology
 * @property {string} trade_date
 * @property {string} initial_accrual_start_date
 * @property {string} step_in_date
 * @property {string} initial_cash_settlement_date
 * @property {string} protection_end_inclusive_date
 * @property {string} final_accrual_end_exclusive_date
 * @property {string} final_premium_payment_date
 */

/**
 * @typedef {Object} _CdsConventions
 * @property {'isda_standard_cds_converter'} profile
 * @property {'https://cdsmodel.com/assets/cds-model/docs/ISDA%20Standard%20CDS%20Contract%20Converter%20Specification%20-%20Sept%204%2C%202009.pdf'} specification_url
 * @property {'weekdays_only'} calendar
 * @property {3} premium_frequency_months
 * @property {'ACT/360'} premium_day_count
 * @property {'Following'} premium_payment_adjustment
 * @property {1} step_in_calendar_days
 * @property {3} initial_settlement_business_days
 * @property {'constant_hazard'} calibration_model
 */

/**
 * @typedef {Object} _ConversionInputs
 * @property {'quoted_spread'} [quote_type]
 * @property {'basis_points'} [spread_unit]
 * @property {50|100|150} quoted_spread_bp
 * @property {number} calibration_recovery_fraction
 */

/**
 * @typedef {Object} _FrozenMtm
 * @property {number} deal_id
 * @property {number} contract_version
 * @property {Product-Output} product
 * @property {number} booking_calculation_id
 * @property {string} booking_receipt_fingerprint
 * @property {string} engine_fingerprint
 * @property {FrozenObject-Output} booking_scenario
 * @property {string} cutoff
 * @property {Array<FactRow>} facts
 */

/**
 * @typedef {Object} _MtmResult
 * @property {string} valuation_date
 * @property {'alive'|'recovery_pending'|'settlement_pending'|'settled'} state
 * @property {(number|null)} economic_dirty_pv_eur
 * @property {(number|null)} residual_pv_eur
 * @property {number} receivables_pv_eur
 * @property {number} cash_confirmed_eur
 * @property {(Array<*>|null)} ci95_eur
 * @property {Array<ResidualFlow>} flows
 */

/**
 * @typedef {Object} _NotionalEvidence
 * @property {'accrued_premium_divided_by_coupon_fraction_and_act_360_fraction'} method
 * @property {'Notional'} workbook_defined_name
 * @property {"'Test Grid'!#REF!"} workbook_reference
 */

/**
 * @typedef {Object} _OisChronology
 * @property {string} anchor_date
 * @property {string} locked_rate_date
 * @property {string} spot_date
 */

/**
 * @typedef {Object} _OisConventions
 * @property {'isda_eur_rfr_2021-04-07'} profile
 * @property {string} specification_date
 * @property {'https://www.cdsmodel.com/documentation.html'} documentation_url
 * @property {'weekdays_only'} calendar
 * @property {-1} locked_rate_business_days
 * @property {2} spot_business_days
 * @property {'ACT/360'} fixed_day_count
 * @property {'Modified Following'} payment_adjustment
 * @property {'1Y'} single_payment_through_tenor
 * @property {12} fixed_frequency_months_beyond_1y
 * @property {'log_linear_discount_factors'} interpolation
 */

/**
 * @typedef {Object} _OisQuote
 * @property {string} source_cells
 * @property {string} tenor
 * @property {number} rate
 */

/**
 * @typedef {Object} _OisQuotes
 * @property {'EUR'} currency
 * @property {'ESTR'} index
 * @property {'ois_swap'} instrument
 * @property {'fraction'} rate_unit
 * @property {'RFR Curve'} source_sheet
 * @property {'A3:C19'} source_range
 * @property {'S'} source_type_code
 * @property {null} source_publication_timestamp
 * @property {null} [source_validation_timestamp]
 * @property {'unverified'} intraday_eligibility
 * @property {'raw_quotes'} readiness
 * @property {_OisChronology} chronology
 * @property {_OisConventions} conventions
 * @property {Array<_OisQuote>} rows
 */

/**
 * @typedef {Object} _OracleTolerances
 * @property {number} cash_eur
 * @property {number} upfront_pct_of_notional_points
 * @property {number} clean_price_per_100_points
 */

/**
 * @typedef {Object} _Provenance
 * @property {'published_historical_benchmark'} kind
 * @property {Array<*>} publishers
 * @property {'https://www.cdsmodel.com/rfr-test-grids.html'} index_url
 * @property {'https://www.cdsmodel.com/assets/cds-model/rfr-test-grids/EUR/EUR_ESTER_20210426.zip'} archive_url
 * @property {'f859e49978d6c8f6d6cc64eff3907ac67f4a1e527c7dcb720f08c09dc5e71a9a'} archive_sha256
 * @property {415381} archive_size_bytes
 * @property {'EUR_ESTER_20210426.xlsx'} workbook_member
 * @property {'79efda2a2d3bdacc377da487a1807c206977a85026192e7c01deca5e9bdc7db5'} workbook_sha256
 * @property {'public_download'} source_access
 * @property {'unverified'} redistribution_rights
 */

/**
 * @typedef {Object} _ScenarioColumns
 * @property {'A'} trade_date
 * @property {'B'} protection_end_inclusive_date
 * @property {'C'} currency
 * @property {'D'} coupon_bp
 * @property {'E'} quoted_spread_bp
 * @property {'F'} calibration_recovery_fraction
 * @property {'G'} clean_upfront_fraction
 * @property {'H'} cash_settlement_eur_buyer_to_seller
 * @property {'I'} clean_price_per_100
 * @property {'J'} days_accrued
 * @property {'K'} accrued_premium_eur
 * @property {'L'} initial_cash_settlement_date
 * @property {'M'} step_in_date
 */

/**
 * @typedef {Object} _ScenarioInput
 * @property {string} id
 * @property {string} source_cells
 * @property {_ConversionInputs} market_inputs
 */

/**
 * @typedef {Object} _ScenarioSource
 * @property {'Test Grid'} sheet
 * @property {_ScenarioColumns} columns
 */

/**
 * @typedef {Object} _WorkbookOracle
 * @property {number} clean_upfront_fraction
 * @property {number} cash_settlement_eur_buyer_to_seller
 * @property {number} clean_price_per_100
 * @property {number} days_accrued
 * @property {number} accrued_premium_eur
 */

/**
 * @typedef {Object} backend__app__api__exotic_pricer__CompareRequest
 * @property {Object} start_receipt
 * @property {Object} end_receipt
 */

/**
 * @typedef {Object} backend__app__core__product__rates_market__PaymentConfirmation
 * @property {number} version
 * @property {RatesSource} source
 * @property {string} available_at
 * @property {(string|null)} validated_at
 * @property {'validated'|'indicative'} status
 * @property {string} fact_id
 * @property {string} schedule_fingerprint
 * @property {string} flow_id
 * @property {string} effect_date
 * @property {number} amount_eur
 * @property {(string|null)} [ingested_at]
 */

/**
 * @typedef {Object} backend__app__services__exotic_product_lifecycle__PaymentConfirmation
 * @property {'payment_confirmed'} kind
 * @property {number} amount_eur
 */

/**
 * GET /api/alerts
 * List Alerts
 * @param {Object} [query]
 * @param {boolean} [query.unread_only]
 * @param {number} [query.limit]
 * @returns {Promise<AlertList>}
 */
export function listAlerts(query = {}) {
  return call('GET', '/api/alerts', { query })
}

/**
 * GET /api/amc/studies
 * Lightweight list of the current user's saved studies, most recent first.
 * @returns {Promise<Array<AmcStudySummary>>}
 */
export function listStudies() {
  return call('GET', '/api/amc/studies')
}

/**
 * GET /api/auth/me
 * Me
 * @returns {Promise<CurrentUser>}
 */
export function me() {
  return call('GET', '/api/auth/me')
}

/**
 * GET /api/auth/options
 * Login Options
 * @returns {Promise<LoginOptions>}
 */
export function loginOptions() {
  return call('GET', '/api/auth/options')
}

/**
 * GET /api/calendar/catalog
 * Calendar Catalog
 * @returns {Promise<CalendarCatalog>}
 */
export function calendarCatalog() {
  return call('GET', '/api/calendar/catalog')
}

/**
 * POST /api/calendar/resolve
 * Une date contractuelle, resolue sur le calendrier de sa devise.
 * @param {BusinessDayRequest} body
 * @returns {Promise<ResolvedBusinessDay>}
 */
export function resolveBusinessDay(body) {
  return call('POST', '/api/calendar/resolve', { body })
}

/**
 * GET /api/deals
 * List Deals
 * @returns {Promise<Array<DealRow>>}
 */
export function listDeals() {
  return call('GET', '/api/deals')
}

/**
 * GET /api/deals/counterparties
 * Eligible Counterparties
 * @returns {Promise<Array<EligibleCounterparty>>}
 */
export function eligibleCounterparties() {
  return call('GET', '/api/deals/counterparties')
}

/**
 * GET /api/deals/{deal_id}
 * Get Deal
 * @param {number|string} deal_id
 * @returns {Promise<DealDetail>}
 */
export function getDeal(deal_id) {
  return call('GET', `/api/deals/${encodeURIComponent(deal_id)}`)
}

/**
 * POST /api/deals/{deal_id}/exotics/explain
 * Explain Exotic Deal
 * @param {number|string} deal_id
 * @param {ExoticDealExplainRequest} body
 * @returns {Promise<ValuationExplain>}
 */
export function explainExoticDeal(deal_id, body) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/exotics/explain`, { body })
}

/**
 * GET /api/deals/{deal_id}/exotics/facts
 * Exotic Facts
 * @param {number|string} deal_id
 * @param {Object} [query]
 * @param {(string|null)} [query.cutoff]
 * @returns {Promise<FactLedger>}
 */
export function exoticFacts(deal_id, query = {}) {
  return call('GET', `/api/deals/${encodeURIComponent(deal_id)}/exotics/facts`, { query })
}

/**
 * POST /api/deals/{deal_id}/exotics/facts
 * Add Exotic Fact
 * @param {number|string} deal_id
 * @param {FactProposal} body
 * @returns {Promise<FactRow>}
 */
export function addExoticFact(deal_id, body) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/exotics/facts`, { body })
}

/**
 * POST /api/deals/{deal_id}/exotics/facts/{fact_id}/decision
 * Decide Fact
 * @param {number|string} deal_id
 * @param {number|string} fact_id
 * @param {FactDecision} body
 * @returns {Promise<FactRow>}
 */
export function decideFact(deal_id, fact_id, body) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/exotics/facts/${encodeURIComponent(fact_id)}/decision`, { body })
}

/**
 * GET /api/deals/{deal_id}/exotics/valuations
 * List Exotic Mtm
 * @param {number|string} deal_id
 * @returns {Promise<Array<ExoticDealMtm>>}
 */
export function listExoticMtm(deal_id) {
  return call('GET', `/api/deals/${encodeURIComponent(deal_id)}/exotics/valuations`)
}

/**
 * POST /api/deals/{deal_id}/exotics/valuations
 * Value Exotic Deal
 * @param {number|string} deal_id
 * @param {ExoticDealMtmRequest} body
 * @returns {Promise<ExoticDealMtm>}
 */
export function valueExoticDeal(deal_id, body) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/exotics/valuations`, { body })
}

/**
 * GET /api/deals/{deal_id}/exotics/valuations/{run_id}
 * Restore the stored result and inputs without depending on the current pricer.
 * @param {number|string} deal_id
 * @param {number|string} run_id
 * @returns {Promise<ExoticDealMtmArchive>}
 */
export function reopenExoticMtm(deal_id, run_id) {
  return call('GET', `/api/deals/${encodeURIComponent(deal_id)}/exotics/valuations/${encodeURIComponent(run_id)}`)
}

/**
 * POST /api/deals/{deal_id}/exotics/valuations/{run_id}/replay
 * Replay Exotic Deal
 * @param {number|string} deal_id
 * @param {number|string} run_id
 * @returns {Promise<ExoticDealReplay>}
 */
export function replayExoticDeal(deal_id, run_id) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/exotics/valuations/${encodeURIComponent(run_id)}/replay`)
}

/**
 * POST /api/deals/{deal_id}/mtm
 * Residual MtM endpoint — see _mtm_core.
 * @param {number|string} deal_id
 * @param {(MtmRequest|null)} body
 * @param {Object} [query]
 * @param {number} [query.n_paths]
 * @param {boolean} [query.stream]
 * @returns {Promise<DealMtm>}
 */
export function dealMtm(deal_id, body, query = {}) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/mtm`, { query, body })
}

/**
 * GET /api/deals/{deal_id}/native/valuations
 * List Mtm
 * @param {number|string} deal_id
 * @returns {Promise<Array<NativeTemplateMtm>>}
 */
export function listMtm(deal_id) {
  return call('GET', `/api/deals/${encodeURIComponent(deal_id)}/native/valuations`)
}

/**
 * POST /api/deals/{deal_id}/native/valuations
 * Value Deal
 * @param {number|string} deal_id
 * @param {NativeTemplateMtmRequest} body
 * @returns {Promise<NativeTemplateMtm>}
 */
export function valueDeal(deal_id, body) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/native/valuations`, { body })
}

/**
 * GET /api/deals/{deal_id}/native/valuations/{run_id}
 * Get Mtm
 * @param {number|string} deal_id
 * @param {number|string} run_id
 * @returns {Promise<NativeTemplateMtm>}
 */
export function getMtm(deal_id, run_id) {
  return call('GET', `/api/deals/${encodeURIComponent(deal_id)}/native/valuations/${encodeURIComponent(run_id)}`)
}

/**
 * POST /api/deals/{deal_id}/native/valuations/{run_id}/replay
 * Replay Mtm
 * @param {number|string} deal_id
 * @param {number|string} run_id
 * @returns {Promise<NativeTemplateReplay>}
 */
export function replayMtm(deal_id, run_id) {
  return call('POST', `/api/deals/${encodeURIComponent(deal_id)}/native/valuations/${encodeURIComponent(run_id)}/replay`)
}

/**
 * GET /api/finance/hist_prices
 * Load daily close prices for backtest replay.
 * @param {Object} [query]
 * @param {string} query.tickers
 * @param {string} [query.start]
 * @param {(string|null)} [query.end]
 * @returns {Promise<HistoricalPrices>}
 */
export function histPrices(query = {}) {
  return call('GET', '/api/finance/hist_prices', { query })
}

/**
 * GET /api/finance/hist_vol
 * Load realized vol/correlation for a current or historical as-of date.
 * @param {Object} [query]
 * @param {string} query.tickers
 * @param {string} [query.period]
 * @param {(string|null)} [query.asof]
 * @param {(number|null)} [query.window_days]
 * @param {boolean} [query.session_aware]
 * @returns {Promise<RealizedMarket>}
 */
export function histVol(query = {}) {
  return call('GET', '/api/finance/hist_vol', { query })
}

/**
 * GET /api/finance/underlyings
 * Le catalogue de sous-jacents, groupé et trié alphabétiquement.
 * @returns {Promise<Array<UnderlyingGroup>>}
 */
export function listUnderlyings() {
  return call('GET', '/api/finance/underlyings')
}

/**
 * POST /api/parse
 * Parse Endpoint
 * @param {ParseRequest} body
 * @returns {Promise<ParseResponse>}
 */
export function parse(body) {
  return call('POST', '/api/parse', { body })
}

/**
 * POST /api/price
 * Price Endpoint
 * @param {PricingRequest} body
 * @returns {Promise<PricingResponse>}
 */
export function price(body) {
  return call('POST', '/api/price', { body })
}

/**
 * POST /api/price/in-life
 * Price In Life
 * @param {InLifePricingRequest} body
 * @returns {Promise<(InLifeEarlyRecall|InLifePrice)>}
 */
export function priceInLife(body) {
  return call('POST', '/api/price/in-life', { body })
}

/**
 * POST /api/price/jobs/backtest
 * Submit Backtest
 * @param {BacktestRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitBacktest(body) {
  return call('POST', '/api/price/jobs/backtest', { body })
}

/**
 * POST /api/price/jobs/backtest-compare
 * Submit Backtest Compare
 * @param {BacktestCompareRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitBacktestCompare(body) {
  return call('POST', '/api/price/jobs/backtest-compare', { body })
}

/**
 * POST /api/price/jobs/grid
 * Submit Grid
 * @param {GridRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitGrid(body) {
  return call('POST', '/api/price/jobs/grid', { body })
}

/**
 * POST /api/price/jobs/implied-funding
 * Submit Implied Funding
 * @param {ImpliedFundingRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitImpliedFunding(body) {
  return call('POST', '/api/price/jobs/implied-funding', { body })
}

/**
 * POST /api/price/jobs/in-life
 * Submit In Life
 * @param {InLifePricingRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitInLife(body) {
  return call('POST', '/api/price/jobs/in-life', { body })
}

/**
 * POST /api/price/jobs/mtf
 * Submit Mtf
 * @param {MtfRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitMtf(body) {
  return call('POST', '/api/price/jobs/mtf', { body })
}

/**
 * POST /api/price/jobs/mtf-compare
 * Submit Mtf Compare
 * @param {MtfComparisonRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitMtfCompare(body) {
  return call('POST', '/api/price/jobs/mtf-compare', { body })
}

/**
 * POST /api/price/jobs/mtf-drilldown
 * Submit Mtf Drilldown
 * @param {MtfDrilldownRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitMtfDrilldown(body) {
  return call('POST', '/api/price/jobs/mtf-drilldown', { body })
}

/**
 * POST /api/price/jobs/paths
 * Submit Paths
 * @param {PathsRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitPaths(body) {
  return call('POST', '/api/price/jobs/paths', { body })
}

/**
 * POST /api/price/jobs/price
 * Submit Price
 * @param {PricingRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitPrice(body) {
  return call('POST', '/api/price/jobs/price', { body })
}

/**
 * POST /api/price/jobs/proba
 * Submit Proba
 * @param {ProbaRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitProba(body) {
  return call('POST', '/api/price/jobs/proba', { body })
}

/**
 * POST /api/price/jobs/profile
 * Submit Profile
 * @param {ProfileRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitProfile(body) {
  return call('POST', '/api/price/jobs/profile', { body })
}

/**
 * POST /api/price/jobs/scenarios
 * Submit Scenarios
 * @param {ScenarioRequest} body
 * @param {Object} [query]
 * @param {boolean} [query.continue_in_background]
 * @returns {Promise<PricingJob>}
 */
export function submitScenarios(body, query = {}) {
  return call('POST', '/api/price/jobs/scenarios', { query, body })
}

/**
 * POST /api/price/jobs/solve
 * Submit Solve
 * @param {SolverRequest} body
 * @returns {Promise<PricingJob>}
 */
export function submitSolve(body) {
  return call('POST', '/api/price/jobs/solve', { body })
}

/**
 * DELETE /api/price/jobs/{job_id}
 * Cancel Job
 * @param {number|string} job_id
 * @returns {Promise<PricingJob>}
 */
export function cancelJob(job_id) {
  return call('DELETE', `/api/price/jobs/${encodeURIComponent(job_id)}`)
}

/**
 * GET /api/price/jobs/{job_id}
 * Job Status
 * @param {number|string} job_id
 * @returns {Promise<PricingJob>}
 */
export function jobStatus(job_id) {
  return call('GET', `/api/price/jobs/${encodeURIComponent(job_id)}`)
}

/**
 * POST /api/products/credit/price
 * Calculate Credit
 * @param {CreditPriceRequest} body
 * @returns {Promise<CreditPriceResponse>}
 */
export function calculateCredit(body) {
  return call('POST', '/api/products/credit/price', { body })
}

/**
 * POST /api/products/exotics/backtest
 * Backtest
 * @param {ExoticBacktestRequest} body
 * @returns {Promise<ExoticBacktestResult>}
 */
export function backtest(body) {
  return call('POST', '/api/products/exotics/backtest', { body })
}

/**
 * POST /api/products/exotics/conserve
 * Conserve Exotic
 * @param {RetainExoticPrice} body
 * @returns {Promise<ExoticProductResponse>}
 */
export function conserveExotic(body) {
  return call('POST', '/api/products/exotics/conserve', { body })
}

/**
 * POST /api/products/exotics/contract-profile
 * Contract Profile
 * @param {ExoticContractProfileCall} body
 * @returns {Promise<ExoticContractProfileResult>}
 */
export function contractProfile(body) {
  return call('POST', '/api/products/exotics/contract-profile', { body })
}

/**
 * POST /api/products/exotics/explain
 * Compare
 * @param {backend__app__api__exotic_pricer__CompareRequest} body
 * @returns {Promise<ValuationExplain>}
 */
export function compare(body) {
  return call('POST', '/api/products/exotics/explain', { body })
}

/**
 * POST /api/products/exotics/explain-native
 * Compare Native
 * @param {(NativeCompareReceipts|NativeCompareArchives)} body
 * @returns {Promise<ValuationExplain>}
 */
export function compareNative(body) {
  return call('POST', '/api/products/exotics/explain-native', { body })
}

/**
 * POST /api/products/exotics/mtf
 * Mark To Future
 * @param {ExoticMtfCall} body
 * @returns {Promise<ExoticMtfResult>}
 */
export function markToFuture(body) {
  return call('POST', '/api/products/exotics/mtf', { body })
}

/**
 * POST /api/products/exotics/paths
 * Preview Paths
 * @param {ReplayRequest} body
 * @returns {Promise<ExoticPaths>}
 */
export function previewPaths(body) {
  return call('POST', '/api/products/exotics/paths', { body })
}

/**
 * POST /api/products/exotics/price
 * Price
 * @param {ExoticPriceBody} body
 * @returns {Promise<ExoticPriceResponse>}
 */
export function priceExotic(body) {
  return call('POST', '/api/products/exotics/price', { body })
}

/**
 * POST /api/products/exotics/rates/calibration
 * Rates Calibration
 * @param {ExoticCalibrationCall} body
 * @returns {Promise<ExoticCalibrationResponse>}
 */
export function ratesCalibration(body) {
  return call('POST', '/api/products/exotics/rates/calibration', { body })
}

/**
 * POST /api/products/exotics/replay
 * Replay
 * @param {ReplayRequest} body
 * @returns {Promise<ReplayResponse>}
 */
export function replayExotic(body) {
  return call('POST', '/api/products/exotics/replay', { body })
}

/**
 * POST /api/products/exotics/reports
 * Prepare Report
 * @param {(KidIndicativeCall|EmtIndicativeCall)} body
 * @returns {Promise<ExoticReportResponse>}
 */
export function prepareReport(body) {
  return call('POST', '/api/products/exotics/reports', { body })
}

/**
 * POST /api/products/exotics/reports/retain
 * Retain Report
 * @param {RetainReportCall} body
 * @returns {Promise<RetainedReport>}
 */
export function retainReport(body) {
  return call('POST', '/api/products/exotics/reports/retain', { body })
}

/**
 * POST /api/products/exotics/summary
 * Summarize
 * @param {SummarySource} body
 * @returns {Promise<SummaryResponse>}
 */
export function summarize(body) {
  return call('POST', '/api/products/exotics/summary', { body })
}

/**
 * POST /api/products/native-reports
 * Native Report
 * @param {(NativeKidCall|NativeEmtCall)} body
 * @returns {Promise<NativeReportResponse>}
 */
export function nativeReport(body) {
  return call('POST', '/api/products/native-reports', { body })
}

/**
 * POST /api/products/native-reports/retain
 * Retain Native Report
 * @param {RetainNativeReport} body
 * @returns {Promise<RetainedNativeReport>}
 */
export function retainNativeReport(body) {
  return call('POST', '/api/products/native-reports/retain', { body })
}

/**
 * POST /api/products/rates/price
 * Calculate Rates
 * @param {RatesPriceRequest} body
 * @returns {Promise<RatesPriceResponse>}
 */
export function calculateRates(body) {
  return call('POST', '/api/products/rates/price', { body })
}

/**
 * POST /api/products/schedule/preview
 * Preview Native Schedule
 * @param {NativeSchedulePreview} body
 * @returns {Promise<SchedulePreparation>}
 */
export function previewNativeSchedule(body) {
  return call('POST', '/api/products/schedule/preview', { body })
}

/**
 * POST /api/products/{product_id}/credit/calculations
 * Retain Credit Calculation
 * @param {number|string} product_id
 * @param {CreditRetentionRequest} body
 * @returns {Promise<CreditRetentionResponse>}
 */
export function retainCreditCalculation(product_id, body) {
  return call('POST', `/api/products/${encodeURIComponent(product_id)}/credit/calculations`, { body })
}

/**
 * GET /api/products/{product_id}/credit/calculations/{calculation_id}
 * Reopen Credit Calculation
 * @param {number|string} product_id
 * @param {number|string} calculation_id
 * @returns {Promise<CreditArchiveResponse>}
 */
export function reopenCreditCalculation(product_id, calculation_id) {
  return call('GET', `/api/products/${encodeURIComponent(product_id)}/credit/calculations/${encodeURIComponent(calculation_id)}`)
}

/**
 * POST /api/products/{product_id}/exotics/book
 * Book Exotic
 * @param {number|string} product_id
 * @param {ExoticBookingRequest} body
 * @returns {Promise<ExoticBookedResponse>}
 */
export function bookExotic(product_id, body) {
  return call('POST', `/api/products/${encodeURIComponent(product_id)}/exotics/book`, { body })
}

/**
 * GET /api/products/{product_id}/exotics/calculations/{calculation_id}
 * Reopen Exotic
 * @param {number|string} product_id
 * @param {number|string} calculation_id
 * @returns {Promise<ExoticProductResponse>}
 */
export function reopenExotic(product_id, calculation_id) {
  return call('GET', `/api/products/${encodeURIComponent(product_id)}/exotics/calculations/${encodeURIComponent(calculation_id)}`)
}

/**
 * POST /api/products/{product_id}/native/book
 * Book Template
 * @param {number|string} product_id
 * @param {ExoticBookingRequest} body
 * @returns {Promise<ExoticBookedResponse>}
 */
export function bookTemplate(product_id, body) {
  return call('POST', `/api/products/${encodeURIComponent(product_id)}/native/book`, { body })
}

/**
 * GET /api/products/{product_id}/native/booking
 * Prepare Booking
 * @param {number|string} product_id
 * @param {Object} [query]
 * @param {number} query.calculation_id
 * @returns {Promise<NativeBookingPreview>}
 */
export function prepareBooking(product_id, query = {}) {
  return call('GET', `/api/products/${encodeURIComponent(product_id)}/native/booking`, { query })
}

/**
 * POST /api/products/{product_id}/rates/calculations
 * Retain Rates Calculation
 * @param {number|string} product_id
 * @param {RatesRetentionRequest} body
 * @returns {Promise<RatesRetentionResponse>}
 */
export function retainRatesCalculation(product_id, body) {
  return call('POST', `/api/products/${encodeURIComponent(product_id)}/rates/calculations`, { body })
}

/**
 * GET /api/products/{product_id}/rates/calculations/{calculation_id}
 * Reopen Rates Calculation
 * @param {number|string} product_id
 * @param {number|string} calculation_id
 * @returns {Promise<RatesCalculationResponse>}
 */
export function reopenRatesCalculation(product_id, calculation_id) {
  return call('GET', `/api/products/${encodeURIComponent(product_id)}/rates/calculations/${encodeURIComponent(calculation_id)}`)
}

/**
 * GET /api/products/{product_id}/valuation-contexts
 * List Native Valuation Contexts
 * @param {number|string} product_id
 * @param {Object} [query]
 * @param {(number|null)} [query.terms_version]
 * @param {number} [query.limit]
 * @param {number} [query.offset]
 * @returns {Promise<NativeContextPage>}
 */
export function listNativeValuationContexts(product_id, query = {}) {
  return call('GET', `/api/products/${encodeURIComponent(product_id)}/valuation-contexts`, { query })
}

/**
 * POST /api/products/{product_id}/valuation-contexts
 * Retain Native Valuation Context
 * @param {number|string} product_id
 * @param {NativeContextRequest} body
 * @returns {Promise<NativeContextResult>}
 */
export function retainNativeValuationContext(product_id, body) {
  return call('POST', `/api/products/${encodeURIComponent(product_id)}/valuation-contexts`, { body })
}

/**
 * GET /api/products/{product_id}/valuation-contexts/{context_id}
 * Reopen Native Valuation Context
 * @param {number|string} product_id
 * @param {number|string} context_id
 * @returns {Promise<NativeContextResult>}
 */
export function reopenNativeValuationContext(product_id, context_id) {
  return call('GET', `/api/products/${encodeURIComponent(product_id)}/valuation-contexts/${encodeURIComponent(context_id)}`)
}

/**
 * POST /api/schedule/generate
 * Build a CONSTAT()/CONSTAT()() date schedule and its year-fraction preview.
 * @param {ScheduleRequest} body
 * @returns {Promise<GeneratedSchedule>}
 */
export function generateSchedule(body) {
  return call('POST', '/api/schedule/generate', { body })
}

/**
 * GET /api/trading/relationships
 * Relationships
 * @returns {Promise<Array<TradingRelationshipRow>>}
 */
export function relationships() {
  return call('GET', '/api/trading/relationships')
}

/**
 * POST /api/v1/structured-indices/athena/issue-batches
 * Submit Issue Batch
 * @param {AthenaIssueBatch} body
 * @returns {Promise<AthenaBatchTicket>}
 */
export function submitIssueBatch(body) {
  return call('POST', '/api/v1/structured-indices/athena/issue-batches', { body })
}

/**
 * POST /api/v1/structured-indices/athena/lifecycle
 * Check Lifecycle
 * @param {AthenaLifecycleRequest} body
 * @returns {Promise<AthenaLifecycleResult>}
 */
export function checkLifecycle(body) {
  return call('POST', '/api/v1/structured-indices/athena/lifecycle', { body })
}

/**
 * POST /api/v1/structured-indices/athena/mtm-batches
 * Submit Mark Batch
 * @param {AthenaMarkBatch} body
 * @returns {Promise<AthenaBatchTicket>}
 */
export function submitMarkBatch(body) {
  return call('POST', '/api/v1/structured-indices/athena/mtm-batches', { body })
}

/**
 * GET /api/v1/structured-indices/athena/pricing-models
 * Pricing Models
 * @returns {Promise<AthenaPricingCatalogue>}
 */
export function pricingModels() {
  return call('GET', '/api/v1/structured-indices/athena/pricing-models')
}

/**
 * POST /api/v1/structured-indices/athena/realized-volatility
 * Apply Structura's estimator to the caller's qualified closing series.
 * @param {AthenaRealizedVolatilityRequest} body
 * @returns {Promise<AthenaRealizedVolatility>}
 */
export function realizeVolatility(body) {
  return call('POST', '/api/v1/structured-indices/athena/realized-volatility', { body })
}

/**
 * POST /api/v1/structured-indices/athena/schedules
 * Resolve candidate dates without any dependency on historical price availability.
 * @param {AthenaScheduleRequest} body
 * @returns {Promise<AthenaScheduleBatch>}
 */
export function generateSchedules(body) {
  return call('POST', '/api/v1/structured-indices/athena/schedules', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/issue-batches
 * Issue Batch
 * @param {ResearchBatch} body
 * @returns {Promise<ResearchBatchTicket>}
 */
export function issueBatch(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/issue-batches', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/lifecycle
 * Lifecycle
 * @param {ResearchLifecycle} body
 * @returns {Promise<ResearchResult>}
 */
export function lifecycle(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/lifecycle', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/long-batches
 * Long Batch
 * @param {LongBatch} body
 * @returns {Promise<ResearchBatchTicket>}
 */
export function longBatch(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/long-batches', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/mtm-batches
 * Mtm Batch
 * @param {ResearchBatch} body
 * @returns {Promise<ResearchBatchTicket>}
 */
export function mtmBatch(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/mtm-batches', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/prepare
 * Prepare
 * @param {ResearchPrepare} body
 * @returns {Promise<PreparedResearch>}
 */
export function prepare(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/prepare', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/replay
 * Replay
 * @param {ResearchReceiptRequest} body
 * @returns {Promise<ResearchReplay>}
 */
export function replayRatesCreditResearch(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/replay', { body })
}

/**
 * POST /api/v1/structured-indices/rates-credit/verify-receipt
 * Verify Receipt
 * @param {ResearchReceiptRequest} body
 * @returns {Promise<ResearchVerification>}
 */
export function verifyReceipt(body) {
  return call('POST', '/api/v1/structured-indices/rates-credit/verify-receipt', { body })
}

/**
 * POST /api/volatility/calibrate
 * Calibrate
 * @param {CalibrationRequest} body
 * @returns {Promise<SmileCalibration>}
 */
export function calibrate(body) {
  return call('POST', '/api/volatility/calibrate', { body })
}

/**
 * POST /api/volatility/left-wing
 * Adjust Left Wing
 * @param {LeftWingRequest} body
 * @returns {Promise<LeftWingAdjustment>}
 */
export function adjustLeftWing(body) {
  return call('POST', '/api/volatility/left-wing', { body })
}

/**
 * POST /api/volatility/validate
 * Validate Surface
 * @param {SurfaceRequest} body
 * @returns {Promise<ValidatedSurface>}
 */
export function validateSurface(body) {
  return call('POST', '/api/volatility/validate', { body })
}
