import unittest
from unittest.mock import patch

from web.services import risk_svc


def _signal(score: int, label: str = 'test') -> dict:
    return {'available': True, 'score': score, 'label': label}


def _thermometer(vix=0, breadth=0, leadership=0, corr=0) -> dict:
    return {
        'vix_term': _signal(vix, 'VIX'),
        'breadth': _signal(breadth, '广度'),
        'leadership': _signal(leadership, '龙头'),
        'correlation': {
            **_signal(corr, '相关性'),
            'avg_corr': 0.45 if corr == 0 else 0.6,
            'enb_corr': 3.2,
            'n': 5,
            'source': 'ib',
        },
        'updated_at': '2026-07-19 10:00:00',
    }


def _leverage(score=10, level='low') -> dict:
    return {
        'generated_at': '2026-07-19T02:00:00+00:00',
        'is_stale': False,
        'market_data_quality': 'delayed_or_near_real_time',
        'summary': {
            'unwind_score': score,
            'unwind_level': level,
            'dominant_market': 'US',
        },
    }


def _dashboard(thermometer: dict, leverage: dict) -> dict:
    with (
        patch.object(risk_svc, 'get_thermometer', return_value=thermometer),
        patch('web.services.leverage_monitor_svc.get_dashboard', return_value=leverage),
    ):
        return risk_svc.get_dashboard()


class RiskDashboardTest(unittest.TestCase):
    def test_empty_holdings_returns_none_and_unavailable_correlation(self):
        with patch('web.services.paper_portfolio_svc.get_paper_holdings_for_risk', return_value=([], {})):
            syms, weights, source = risk_svc._get_holdings()
            corr = risk_svc._portfolio_correlation()
        self.assertEqual((syms, weights, source), ([], {}, 'none'))
        self.assertFalse(corr['available'])
        self.assertEqual(corr['source'], 'none')

        thermometer = _thermometer(vix=0)
        thermometer['correlation'] = corr
        result = _dashboard(thermometer, _leverage())
        self.assertFalse(result['pillars']['portfolio']['available'])
        self.assertEqual(result['pillars']['portfolio']['level'], 'unknown')
        self.assertEqual(result['overall']['level'], 'low')

    def test_single_mid_pillar_is_overall_mid(self):
        result = _dashboard(_thermometer(vix=1), _leverage())
        self.assertEqual(result['pillars']['market']['level'], 'low')
        self.assertEqual(result['pillars']['portfolio']['level'], 'low')
        self.assertEqual(result['overall']['level'], 'low')

        result = _dashboard(_thermometer(vix=2), _leverage())
        self.assertEqual(result['pillars']['market']['level'], 'mid')
        self.assertEqual(result['overall']['level'], 'mid')

    def test_two_mid_pillars_upgrade_to_high_by_resonance(self):
        result = _dashboard(
            _thermometer(vix=2, corr=1),
            _leverage(score=40, level='mid'),
        )
        self.assertEqual(result['pillars']['market']['level'], 'mid')
        self.assertEqual(result['pillars']['portfolio']['level'], 'mid')
        self.assertEqual(result['pillars']['leverage']['level'], 'mid')
        self.assertEqual(result['overall']['level'], 'high')

    def test_high_portfolio_risk_does_not_generate_forced_sell_action(self):
        result = _dashboard(_thermometer(corr=2), _leverage())
        self.assertEqual(result['pillars']['portfolio']['level'], 'high')
        self.assertEqual(result['overall']['level'], 'high')
        self.assertIn('暂停新增同主题仓位', result['advice']['tactical'])
        self.assertFalse(result['automated_action'])

    def test_unavailable_correlation_does_not_affect_overall_risk(self):
        thermometer = _thermometer(corr=2)
        thermometer['correlation'] = {'available': False, 'error': '模拟盘暂无持仓', 'source': 'none'}
        result = _dashboard(thermometer, _leverage())
        self.assertFalse(result['pillars']['portfolio']['available'])
        self.assertEqual(result['pillars']['portfolio']['level'], 'unknown')
        self.assertEqual(result['overall']['level'], 'low')

    def test_get_holdings_reads_paper_portfolio_without_ib(self):
        with patch(
            'web.services.paper_portfolio_svc.get_paper_holdings_for_risk',
            return_value=(['NVDA', 'AVGO'], {'NVDA': 0.6, 'AVGO': 0.4}),
        ):
            syms, weights, source = risk_svc._get_holdings()
        self.assertEqual(source, 'paper')
        self.assertEqual(syms, ['NVDA', 'AVGO'])
        self.assertAlmostEqual(weights['NVDA'], 0.6)

        thermometer = _thermometer(corr=2)
        thermometer['correlation']['source'] = 'paper'
        result = _dashboard(thermometer, _leverage())
        self.assertTrue(result['pillars']['portfolio']['available'])
        self.assertEqual(result['pillars']['portfolio']['level'], 'high')
        self.assertEqual(result['overall']['level'], 'high')

    def test_risk_and_leverage_default_open_uses_disk_cache_without_network(self):
        import json
        import tempfile
        from datetime import datetime, timezone
        from pathlib import Path
        from web.services import leverage_monitor_svc

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            thermo_cache = tmp_path / '.risk_thermometer_cache.json'
            lev_cache = tmp_path / '.leverage_monitor_cache.json'
            finra_cache = tmp_path / '.finra_margin_cache.json'

            thermo_cache.write_text(json.dumps(_thermometer(vix=1)), encoding='utf-8')
            lev_payload = {
                'generated_at': '2026-01-01T00:00:00+00:00',  # 故意远超 15 分钟
                'is_stale': False,
                'market_data_quality': 'delayed_or_near_real_time',
                'methodology_version': leverage_monitor_svc.METHODOLOGY_VERSION,
                'markets': {'us': {'unwind_score': 18.0, 'unwind_level': 'low'}},
                'funding': {'us': {'available': True}},
                'summary': {'unwind_score': 18.0, 'unwind_level': 'low', 'state_label': '平稳'},
                'products': [],
            }
            lev_cache.write_text(json.dumps(lev_payload), encoding='utf-8')
            finra_cache.write_text(json.dumps({
                'available': True,
                'latest_value': 850000.0,
                'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            }), encoding='utf-8')

            with (
                patch.object(risk_svc, '_CACHE_FILE', thermo_cache),
                patch.object(risk_svc, '_MEM_THERMO', None),
                patch.object(risk_svc, '_vix_term_structure', side_effect=AssertionError('不应联网')),
                patch.object(risk_svc, '_breadth_and_leadership', side_effect=AssertionError('不应重算')),
                patch.object(risk_svc, '_portfolio_correlation', return_value={'available': False, 'source': 'none'}),
                patch.object(leverage_monitor_svc, '_CACHE_FILE', lev_cache),
                patch.object(leverage_monitor_svc, '_FINRA_CACHE_FILE', finra_cache),
                patch.object(leverage_monitor_svc, '_MEM_CACHE', None),
                patch.object(leverage_monitor_svc, '_build_dashboard', side_effect=AssertionError('不应联网重算')),
                patch.object(leverage_monitor_svc, '_with_current_personal', side_effect=lambda p: p),
                patch('web.services.leverage_monitor_svc.requests.get', side_effect=AssertionError('不应请求 FINRA')),
            ):
                got_thermo = risk_svc.get_thermometer(force=False)
                self.assertEqual(got_thermo['vix_term']['score'], 1)
                got_lev = leverage_monitor_svc.get_dashboard(force=False)
                self.assertEqual(got_lev['summary']['unwind_score'], 18.0)
                got_finra = leverage_monitor_svc._fetch_us_margin(force=False)
                self.assertTrue(got_finra['available'])
                self.assertEqual(got_finra['latest_value'], 850000.0)

    def test_fear_greed_parse_and_disk_cache_without_network(self):
        import json
        import tempfile
        from pathlib import Path

        sample = {
            'fear_and_greed': {
                'score': 29.37,
                'rating': 'fear',
                'timestamp': '2026-12-09T12:31:04+00:00',
                'previous_close': 30.68,
                'previous_1_week': 43.2,
                'previous_1_month': 31.51,
                'previous_1_year': 40.94,
            },
            'fear_and_greed_historical': {
                'data': [
                    {'x': 1796688000000.0, 'y': 29.4, 'rating': 'fear'},
                    {'x': 1796774400000.0, 'y': 29.37, 'rating': 'fear'},
                ]
            },
        }
        parsed = risk_svc._parse_fear_greed_payload(sample)
        self.assertTrue(parsed['available'])
        self.assertEqual(parsed['score'], 29.4)
        self.assertEqual(parsed['label'], '恐惧')
        self.assertEqual(parsed['previous_1_week'], 43.2)
        self.assertEqual(len(parsed['history']), 2)

        with tempfile.TemporaryDirectory() as tmp:
            fg_file = Path(tmp) / '.fear_greed_cache.json'
            fg_file.write_text(json.dumps(parsed), encoding='utf-8')
            with (
                patch.object(risk_svc, '_FEAR_GREED_CACHE_FILE', fg_file),
                patch.object(risk_svc, '_MEM_FEAR_GREED', None),
            ):
                got = risk_svc.get_fear_greed(force=False)
                self.assertTrue(got['available'])
                self.assertEqual(got['score'], 29.4)
                self.assertEqual(got['label'], '恐惧')


if __name__ == '__main__':
    unittest.main()
