"""Contract edges beyond the four P07 acceptance examples; no database required."""
import json
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from hotel_booking.api import create_app
from hotel_booking.reservations import BookingService
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms import Room
from test_api import MAYA, SEARCH, new_client


class ApiContractTests(unittest.TestCase):
    def test_invalid_bodies_and_content_types(self):
        with new_client() as client:
            for body in [None, [], {}, {**MAYA, 'guestName': ''}, {**MAYA, 'room': 7}]:
                with self.subTest(body=body):
                    response = client.post('/reservations', json=body)
                    self.assertEqual(400, response.status_code)
                    self.assertEqual('InvalidRequest', response.json()['title'])
            for content, headers in [('{', {'Content-Type': 'application/json'}),
                                     (json.dumps(MAYA), {'Content-Type': 'text/plain'}),
                                     (json.dumps(MAYA), {})]:
                with self.subTest(headers=headers, content=content):
                    response = client.post('/reservations', content=content, headers=headers)
                    self.assertEqual(400, response.status_code)
                    self.assertEqual('application/problem+json', response.headers['content-type'])
                    self.assertEqual('InvalidRequest', response.json()['title'])

    def test_dates_limits_and_unknown_room(self):
        with new_client() as client:
            for value in ['', '20261112', '2026-02-30', '2026-11-12T00:00:00']:
                response = client.get('/rooms/availability', params={'checkIn': value, 'checkOut': '2026-11-14'})
                self.assertEqual((400, 'InvalidDates'), (response.status_code, response.json()['title']))
            for limit in ['0', '101', '-1', '1.5', 'a', '']:
                response = client.get(SEARCH + '&limit=' + limit)
                self.assertEqual((400, 'InvalidRequest'), (response.status_code, response.json()['title']))
            response = client.post('/reservations', json={**MAYA, 'room': 'R99'})
            self.assertEqual((400, 'UnknownRoom'), (response.status_code, response.json()['title']))

    def test_cursor_order_custom_types_and_empty_last_page(self):
        rooms = [Room('R8', 'Deluxe'), Room('R7', 'Standard'), Room('R10', 'Family')]
        service = BookingService(rooms, InMemoryReservationStore(), None)

        @contextmanager
        def unit_of_work():
            yield service

        with TestClient(create_app(rooms, unit_of_work)) as client:
            first = client.get(SEARCH + '&limit=1').json()
            self.assertEqual([{'number': 'R10', 'type': 'Family'}], first['rooms'])
            self.assertEqual('R10', first['next'])
            second = client.get(SEARCH + '&limit=1&after=R10').json()
            self.assertEqual('R7', second['next'])
            last = client.get(SEARCH + '&limit=1&after=R7').json()
            self.assertEqual([{'number': 'R8', 'type': 'Deluxe'}], last['rooms'])
            self.assertIsNone(last['next'])
            empty = client.get(SEARCH + '&after=R8').json()
            self.assertEqual([], empty['rooms'])
            self.assertIsNone(empty['next'])

    def test_notification_failure_still_returns_created(self):
        class FailingSender:
            def send_confirmation(self, confirmation):
                raise RuntimeError('simulated delivery failure')

        rooms = [Room('R7', 'Standard')]
        service = BookingService(rooms, InMemoryReservationStore(), FailingSender())

        @contextmanager
        def unit_of_work():
            yield service

        with TestClient(create_app(rooms, unit_of_work)) as client:
            response = client.post('/reservations', json=MAYA)
            self.assertEqual(201, response.status_code)
            self.assertTrue(response.json()['notificationFailed'])
            self.assertEqual([], client.get(SEARCH).json()['rooms'])

    def test_contract_served_from_another_working_directory(self):
        expected = (Path(__file__).resolve().parent / 'docs/openapi.yaml').read_text()
        from contextlib import chdir
        with new_client() as client, TemporaryDirectory() as directory, chdir(directory):
            response = client.get('/openapi.yaml')
            self.assertEqual(200, response.status_code)
            self.assertEqual(expected, response.text)
            self.assertEqual('application/yaml', response.headers['content-type'])
            self.assertEqual(404, client.get('/openapi.json').status_code)
