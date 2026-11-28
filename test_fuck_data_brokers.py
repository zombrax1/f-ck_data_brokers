"""Tests. Run with:  python -m unittest -v

Everything runs in a temporary folder with made-up people and brokers. Nothing is sent and nothing is downloaded.
"""
import json
import os
import re
import ssl
import subprocess
import tempfile
import contextlib
import io
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import fuck_data_brokers as fdb

REGISTRY = (
    '﻿Broker ID,Data broker name:,"Doing Business As (DBA)\n if applicable:",Data broker primary website:,'
    'Data broker primary contact email address:,Data broker country:,'
    "Data broker's primary website that contains details on how consumers can exercise their CA Consumer Privacy rights:\n"
    + ''.join(str(n) + ',Example Broker ' + str(n) + ',,https://broker' + str(n) + '.example.com,Privacy@Broker' + str(n) + '.example.com,US,https://broker'
              + str(n) + '.example.com/privacy\n' for n in range(1, 31))
    + 'x,Not A Row,,,,,\n'
)

OREGON = (
    'LICENSE NO.,FACILITY NAME,DOING BUSINESS AS,UPDATE DATE,OPT OUT EMAIL,OPT OUT STREET ADDRESS,OPT OUT PHONE,OPT OUT WEBSITE,ADDITIONAL WEBSITE,OPT OUT OTHER METHODS,OPT OUT NARRATIVE\n'
    '"DATA-00009","Example Broker 7 LLC","Seven","01/03/2025","OptOut@Broker7.example.com","1 Sample Street","555-0100","broker7.example.com","","https://broker7.example.com/dont_sell","Visit our page"\n'
    '"DATA-00010","Brand New Broker LLC","","11/07/2025","privacy@brandnew.example.com","","","brandnew.example.com","","call us","Email us"\n'
    '"DATA-00011","Form Only Broker Inc","","12/16/2025","","","","formonly.example.com","","",""\n'
    '"","No Licence Row","","","","","","","","",""\n'
)
TEXAS = (
    'Registration Number,Full Legal Name,Data Broker Email Address,Website,Consumer Rights Link\n'
    '20240001,"Brand New Broker, LLC",tx@brandnew.example.com,brandnew.example.com,https://brandnew.example.com/rights\n'
    '20240002,Texas Only Broker LLC,Privacy@TexasOnly.example.com,www.texasonly.example.com,https://texasonly.example.com/optout\n'
    'n/a,No Number Row,,,\n'
)



class Case(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        os.environ['FDB_HOME'] = self.folder.name
        for key in ('FDB_SMTP_HOST', 'FDB_SMTP_PASS', 'FDB_SMTP_USER'):
            os.environ.pop(key, None)
        self.state = fdb.load()
        # The tests build their own lists; the platform file shipped with the tool is used only by the tests that say so.
        self.platforms, fdb.APPS_LIST = fdb.APPS_LIST, Path(self.folder.name, 'no-platforms.json')

    def tearDown(self):
        fdb.APPS_LIST = self.platforms
        self.folder.cleanup()

    def person(self, place='california'):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', place)
        fdb.import_registry(self.state, REGISTRY)

    def sent_request(self, place='california'):
        self.person(place)
        request = fdb.prepare(self.state, 1)[0]
        fdb.mark_sent(self.state, [request['ref']])
        return request

    def test_profile_rejects_nonsense_and_keeps_only_the_minimum(self):
        for name, email, place in [('Avery', 'avery@example.com', 'california'), ('Avery Exampleton', 'nope', 'california'), ('Avery Exampleton', 'avery@example.com', 'mars')]:
            with self.assertRaises(fdb.Oops):
                fdb.set_profile(self.state, name, email, '', '', '', place)
        profile = fdb.set_profile(self.state, '  Avery   Exampleton ', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california')
        self.assertEqual(profile['name'], 'Avery Exampleton')
        self.assertEqual(sorted(profile), ['city', 'country', 'email', 'name', 'place', 'region'], 'no street, birthday or ID is ever stored')
        with self.assertRaises(fdb.Oops):
            fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'california', 'nope')
        with self.assertRaises(fdb.Oops):
            fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'california', 'avery@example.com')
        both = fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california', 'avery.other@example.com')
        self.assertEqual(both['email2'], 'avery.other@example.com')
        self.assertIn('Other email address: avery.other@example.com', '\n'.join(fdb.details(both)))
        self.assertEqual(fdb.own_emails(both), ['avery@example.com', 'avery.other@example.com'])
        cleared = fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california', '')
        self.assertNotIn('email2', cleared)

    def test_registry_import_reads_real_columns_and_invents_nothing(self):
        counts = fdb.import_registry(self.state, REGISTRY)
        self.assertEqual(counts, {'in_registry': 30, 'new': 30, 'with_email': 30})
        broker = self.state['brokers']['ca-7']
        self.assertEqual(broker['name'], 'Example Broker 7')
        self.assertEqual(broker['email'], 'privacy@broker7.example.com')
        self.assertEqual(broker['rights_url'], 'https://broker7.example.com/privacy')
        self.assertEqual(fdb.import_registry(self.state, REGISTRY)['new'], 0, 'importing twice adds nothing')
        with self.assertRaises(fdb.Oops):
            fdb.import_registry(self.state, 'Wrong,Columns\n1,2\n')
        with self.assertRaises(fdb.Oops):
            fdb.import_registry(self.state, REGISTRY.split('\n')[0] + '\n' + '\n'.join(REGISTRY.split('\n')[2:5]) + '\n')

    def test_each_place_gets_its_own_law_and_the_letter_carries_no_street_address(self):
        cites = {'california': '1798.105', 'us_other': 'my state of residence', 'quebec': 'section 28.1', 'canada_other': 'Principle 4.3.8', 'eu': 'Article 17(1) of the General Data Protection Regulation',
                 'uk': 'UK General Data Protection Regulation', 'brazil': 'Law No. 13,709/2018', 'other': 'your privacy policy'}
        for place, cite in cites.items():
            state = {'profile': None, 'brokers': {}, 'requests': {}}
            fdb.set_profile(state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', place)
            fdb.add_broker(state, 'Example Broker', 'privacy@broker.example.com')
            request = fdb.prepare(state)[0]
            self.assertIn(cite, request['body'], place)
            self.assertIn('This is my own request', request['body'])
            self.assertIn('Full legal name: Avery Exampleton', request['body'])
            self.assertIn('City and region (no street address): Sampleville, CA, USA', request['body'])
            self.assertIn(request['ref'], request['subject'])
            self.assertTrue(Path(request['draft']).exists())
        self.assertEqual(set(fdb.PLACES[p][1] for p in fdb.PLACES), set(fdb.LAW_TEXT), 'every place has a letter')
        self.assertEqual(set(fdb.LAW_TEXT), set(fdb.DEADLINE_DAYS) & set(fdb.REGULATOR) & set(fdb.LAW_NAME))

    def test_letters_are_written_once_per_broker_and_respect_the_limit(self):
        self.person()
        self.assertEqual(len(fdb.prepare(self.state, 5)), 5)
        self.assertEqual(len(fdb.prepare(self.state, 100)), 25)
        self.assertEqual(fdb.prepare(self.state, 100), [], 'nobody is written to twice')
        refs = list(self.state['requests'])
        self.assertEqual(len(fdb.mark_sent(self.state, refs)), 30)
        self.assertEqual(fdb.mark_sent(self.state, refs), [], 'sent once')
        request = self.state['requests'][refs[0]]
        self.assertEqual(request['due_at'] - request['sent_at'], 45 * fdb.DAY)

    def test_replies_are_read_for_what_they_mean(self):
        cases = {
            'Your information has been deleted from our systems.': 'done',
            'We have removed your records and opted you out of future sales.': 'done',
            'We were unable to locate any records matching the information provided.': 'no_record',
            'To proceed, please send a copy of your government-issued photo ID.': 'wants_id',
            'Please submit your request through our privacy portal.': 'use_form',
            'This mailbox does not accept privacy requests by email.': 'use_form',
            'We need additional information to locate your record.': 'wants_details',
            'We are unable to process your request.': 'refused',
            'Your request has been denied.': 'refused',
            'Thank you for contacting us. We have received your request. Ticket 48213.': 'received',
            'Greetings from the support team.': 'unclear',
            # Replies that were once misread. A wrong "no record" would close a request that is still open.
            'We do not have sufficient information to verify your identity. Please provide additional information.': 'wants_details',
            'Your data will be deleted within 45 days.': 'received',
            'Your request cannot be completed at this time.': 'refused',
            'We have not deleted your data because we could not verify you.': 'refused',
            'Unfortunately your information cannot be removed.': 'refused',
            'We have no record of you in our systems.': 'no_record',
            'We do not hold any personal information about you.': 'no_record',
            'To opt out, please visit https://example.com/optout': 'use_form',
            'Please click the link below to verify your email address and confirm your request.': 'click_link',
            'Your information has been deleted. If you need additional information, contact us.': 'done',
            # Something that will happen later, or is not needed, is not what the reply says now.
            'We will be in touch once all necessary actions have been completed.': 'received',
            'We will contact you if we need any additional information.': 'received',
            'You do not need to fill in the opt-out form.': 'unclear',
            'It has not been completed yet. Our team will email you when it is done.': 'received',
            # ... and the rest of a reply still counts.
            'After review, your information has been deleted.': 'done',
            'If you want us to proceed, please send a copy of your passport.': 'wants_id',
            'Once you provide additional information, we will continue.': 'wants_details',
            'You do not need to call us. Please submit your request through our privacy portal.': 'use_form',
        }
        for text, kind in cases.items():
            self.assertEqual(fdb.classify(text), kind, text)
        self.assertEqual(set(fdb.MEANING), {kind for kind, _ in fdb.REPLY_RULES} | {'unclear'})

    def test_real_replies_that_were_misread(self):
        # An acknowledgement that was read as "done", which would have closed the request and stopped the reminders.
        acknowledgement = (
            'Hi, Thank you for contacting us. We\'re writing to confirm that we have received your privacy request and have '
            'begun processing it in accordance with applicable privacy regulations. Our team is now working on your request, '
            'and we will be in touch if we need any additional information from you or once all necessary actions have been '
            'completed. If you have any questions or need additional assistance, please feel free to contact us. '
            'Reference Code: 0000. Regards, Privacy Officer')
        self.assertEqual(fdb.classify(acknowledgement), 'received')
        # A status update that was read as "use our form", though it says the form is not needed.
        status = (
            'Thank you for following up, and we apologize for the delay in getting back to you. Here is where your request '
            'stands. The deletion request we submitted for you on November 26 is on file with our Data Privacy team under '
            'reference #0000. It has not been completed yet, so your information can still appear on our site until it is. '
            'You do not need to submit another request or fill in the opt-out form. The request on file covers it. Our Data '
            'Privacy team will email you directly once it is completed, or if they need anything more from you to verify the '
            'request. We are closing this ticket only because your question has been answered. Your removal request itself '
            'stays open with the Data Privacy team under reference #0000.')
        self.assertEqual(fdb.classify(status), 'received')

    def test_a_reply_it_cannot_read_is_taught_once_and_read_from_then_on(self):
        request = self.sent_request('california')
        odd = 'Your file is now in the purge queue with our vendor.'
        first = fdb.read_reply(self.state, request['ref'], odd)
        self.assertEqual(first['kind'], 'unclear')
        self.assertIn('teach', first['meaning'])
        # What it is taught must be a meaning it knows and plain words that say nothing about the person.
        for kind, phrase in [('nonsense', 'purge queue'), ('unclear', 'purge queue'), ('received', 'queue'),
                             ('received', 'ticket 4471 purge queue'), ('received', 'write to sample@example.com please'), ('received', 'see example.com/optout page')]:
            with self.assertRaises(fdb.Oops, msg=phrase):
                fdb.teach(self.state, kind, phrase)
        self.assertEqual(fdb.teach(self.state, 'received', '  In the PURGE queue ')['share'], ['received: in the purge queue'])
        self.assertEqual(fdb.read_reply(self.state, request['ref'], odd)['kind'], 'received')
        # Teaching the same words again changes the rule; it does not pile up.
        fdb.teach(self.state, 'done', 'in the purge queue')
        self.assertEqual(fdb.share(self.state), ['done: in the purge queue'])
        # What a person teaches is checked before the built-in rules.
        self.assertEqual(fdb.classify('We have received your request.', [['refused', 'received your request']]), 'refused')
        self.assertEqual(fdb.classify(odd), 'unclear')
        self.assertTrue(all(len(rule) == 2 and rule[0] in fdb.MEANING for rule in fdb.LEARNED))

    def test_more_than_brokers_lists_only_steps_for_where_the_person_lives_each_with_its_official_page(self):
        seen = set()
        for place in fdb.PLACES:
            fdb.set_profile(self.state, 'Sample Person', 'sample@example.com', 'Town', '', '', place)
            steps = fdb.more(self.state)
            seen.update(steps)
            self.assertTrue(all('https://' in step for step in steps), place)
            self.assertEqual(bool(steps), place not in ('brazil', 'other'), place)
        self.assertEqual(len(seen), len(fdb.MORE))
        self.assertTrue(all(place in fdb.PLACES for places, _ in fdb.MORE for place in places))
        fdb.set_profile(self.state, 'Sample Person', 'sample@example.com', 'Town', '', '', 'uk')
        self.assertTrue(all('Do Not Call' not in step and 'credit' not in step.lower() for step in fdb.more(self.state)))

    def test_a_bounce_a_moved_address_and_a_broker_that_said_done_long_ago(self):
        request = self.sent_request('california')
        ref, broker = request['ref'], self.state['brokers'][request['broker']]
        domain = broker['email'].split('@')[1]
        # An address somewhere else is never believed, whatever the reply says.
        elsewhere = fdb.read_reply(self.state, ref, 'This mailbox is no longer monitored. Please write to privacy@somewhere-else.example instead.')
        self.assertEqual((elsewhere['kind'], request['state'], broker['email'].split('@')[1]), ('moved', 'sent', domain))
        # An address on the broker's own domain is, and the same letter is ready to go there.
        moved = fdb.read_reply(self.state, ref, 'Please send your request to dsar@' + domain + ' instead. Thank you.')
        self.assertEqual((moved['kind'], request['state'], broker['email']), ('moved', 'draft', 'dsar@' + domain))
        self.assertIn(ref, [item['ref'] for item in fdb.unsent(self.state)])
        fdb.mark_sent(self.state, [ref])
        # A bounce is not silence to be chased: the request stops at "their address is dead", or moves to their form.
        bounce = 'Delivery Status Notification (Failure). Address not found. Your message was not delivered. Subject: ' + request['subject']
        self.assertEqual(fdb.classify(bounce), 'bounced')
        self.assertEqual(fdb.read_reply(self.state, '', bounce)['kind'], 'bounced')
        self.assertIn(request['state'], ('bounced', 'form'))
        self.assertEqual(fdb.chase(self.state)['reminders'], [])
        fdb.status(self.state)
        # A broker that said "done" is left alone for AGAIN_DAYS, then asked again with a new letter.
        request['state'] = 'done'
        self.assertNotIn(request['broker'], [r['broker'] for r in fdb.prepare(self.state, 999)])
        request['sent_at'] = fdb.now() - (fdb.AGAIN_DAYS + 1) * fdb.DAY
        again = [r for r in fdb.prepare(self.state, 999) if r['broker'] == request['broker']]
        self.assertEqual(len(again), 1)
        self.assertNotEqual(again[0]['ref'], ref)
        self.assertEqual(fdb.prepare(self.state, 999), [])
        for text, kind in {'Your information has been deleted. Questions? Write to privacy@example.com instead of replying.': 'done',
                           'This mailbox is not monitored. Please use our web form.': 'use_form',
                           'We have received your request and will respond within 45 days.': 'received'}.items():
            self.assertEqual(fdb.classify(text), kind, text)

    def test_replies_are_read_from_the_persons_own_mailbox_without_changing_it(self):
        from email.message import EmailMessage
        request = self.sent_request('california')
        ref, broker, calls = request['ref'], self.state['brokers'][request['broker']], []
        draft = fdb.prepare(self.state, 1)[0]

        def mail(sender, subject, body, ident, markup=False):
            message = EmailMessage()
            message['From'], message['Subject'], message['Message-ID'] = sender, subject, ident
            message.set_content(body, subtype='html' if markup else 'plain')
            return bytes(message)

        domain = broker['email'].split('@')[1]
        box = {b'1': mail('Privacy Team <noreply@' + domain + '>', 'Re: ' + request['subject'], '<p>Your information <b>has&nbsp;been deleted</b>. We&#39;re done.</p>', '<one@example.com>', True),
               b'2': mail('helper@somewhere-else.example', 'Re: ' + request['subject'], 'Please send a copy of your passport.', '<two@example.com>'),
               b'3': mail(self.state['profile']['email'], request['subject'], 'my own letter', '<three@example.com>')}

        class Mailbox:
            def __init__(self, host, ssl_context=None):
                calls.append(('connect', host, ssl_context is not None))

            def __enter__(self):
                return self

            def __exit__(self, *problem):
                return False

            def login(self, user, password):
                calls.append(('login', user, password))
                if password != 'app-password-for-test':
                    raise fdb.imaplib.IMAP4.error('AUTHENTICATIONFAILED')

            def select(self, folder, readonly=False):
                calls.append(('select', folder, readonly))

            def search(self, charset, key, value):
                calls.append(('search', key, value))
                return 'OK', [b' '.join(sorted(box)) if value == '"' + ref + '"' else b'']

            def fetch(self, number, what):
                calls.append(('fetch', what))
                return 'OK', [(b'x', box[number]), b')']

        with self.assertRaises(fdb.Oops, msg='a provider it does not know is said so, not guessed'):
            fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual(calls, [])
        os.environ['FDB_IMAP_HOST'] = 'imap.example.com'
        self.addCleanup(os.environ.pop, 'FDB_IMAP_HOST', None)
        with self.assertRaises(fdb.Oops):
            fdb.inbox(self.state, 'wrong', Mailbox)
        found = fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual([item['kind'] for item in found], ['done', 'stranger'])
        self.assertEqual(request['state'], 'done', 'the reply from the broker\'s own domain was acted on; the stranger\'s was not')
        self.assertIn('somewhere-else.example', found[1]['meaning'])
        # It only looks: the folder is opened read-only, messages are peeked at, and only its own references are searched for.
        self.assertIn(('select', 'INBOX', True), calls)
        self.assertEqual({call[1] for call in calls if call[0] == 'fetch'}, {'(BODY.PEEK[])'})
        self.assertEqual({call[2] for call in calls if call[0] == 'search'}, {'"' + ref + '"'}, 'a letter that was never sent is not searched for')
        self.assertTrue(all(call[2] for call in calls if call[0] == 'connect'))
        self.assertNotIn(draft['ref'], str(calls))
        # A second look reads nothing twice.
        self.assertEqual(fdb.inbox(self.state, 'app-password-for-test', Mailbox), [])
        self.assertNotIn('app-password-for-test', json.dumps(self.state))

    def test_a_platform_is_never_written_to_unless_named_and_its_account_is_left_alone_unless_asked(self):
        shipped = json.loads(self.platforms.read_text(encoding='utf-8'))
        self.assertGreater(len(shipped['platforms']), 10)
        for entry in shipped['platforms']:
            self.assertEqual(sorted(set(entry) - {'name', 'email', 'website', 'rights_url', 'delete_url', 'export_url', 'evidence', 'checked'}), [], entry['name'])
            self.assertRegex(entry['evidence'], r'^https://', entry['name'] + ' says where it was read')
            self.assertRegex(entry['checked'], r'^\d{4}-\d\d-\d\d$')
            self.assertTrue(all(str(value).startswith('https://') for key, value in entry.items() if key.endswith('_url')), entry['name'])
        fdb.APPS_LIST = self.platforms
        found = fdb.read_more()
        self.assertEqual(len(found), len(shipped['platforms']), 'every shipped platform has a name, a way to reach it and evidence')
        self.assertTrue(all(key.startswith('app-') and broker['source'] == 'platform, read on its own pages' for key, broker in found.items()))
        self.person('eu')
        fdb.take(self.state, found)
        named = next(broker for broker in found.values() if broker['email'])
        # The routine, plain letters and the forms page never touch a platform.
        everyone = fdb.prepare(self.state, 9999) + fdb.prepare_forms(self.state, 9999)
        self.assertGreater(len(everyone), 5)
        self.assertFalse([r for r in everyone if r['broker'].startswith('app-')])
        self.assertEqual(fdb.prepare(self.state, 9999), [], 'a second pass, as the routine makes, still writes to no platform')
        self.assertFalse([r for r in self.state['requests'].values() if r['broker'].startswith('app-')])
        # Named, it gets a letter that leaves the account alone.
        kept = fdb.prepare(self.state, 5, named['name'])
        self.assertEqual(len(kept), 1)
        self.assertIn('I am not asking you to close it', kept[0]['body'])
        self.assertIn('Article 17', kept[0]['body'], 'the law of the place the person lives is still the one quoted')
        self.assertNotIn('closes the account', kept[0]['body'])
        self.assertNotIn('I am not pointing to one listing', kept[0]['body'])
        # Asked for everything, the letter says so in words nobody can misread. An AI cannot ask for that.
        del self.state['requests'][kept[0]['ref']]
        everything = fdb.prepare(self.state, 5, named['name'], everything=True)
        self.assertIn('this closes the account and cannot be undone', everything[0]['body'])
        self.assertNotIn('I am not asking you to close it', everything[0]['body'])
        del self.state['requests'][everything[0]['ref']]
        fdb.save(self.state)
        written = fdb.call_tool('fdb_write_letters', {'match': named['name'], 'everything': 'yes'})
        self.assertEqual(written['written'], 1)
        self.assertIn('I am not asking you to close it', Path(written['letters'][0]['draft']).read_text(encoding='utf-8').replace('=\n', ''))
        # "everything" changes nothing for a broker: its letter is the same one as before.
        broker = next(b for key, b in self.state['brokers'].items() if key.startswith('ca-'))
        profile = self.state['profile']
        self.assertEqual(fdb.first_letter(profile, broker, 'gdpr', 'req-00000000'), fdb.first_letter(profile, broker, 'gdpr', 'req-00000000', None))
        # The company's own pages are shown, and the list reports a platform as what it is.
        listed = fdb.apps(self.state, named['name'])
        self.assertEqual([item['name'] for item in listed], [named['name']])
        self.assertEqual(len(fdb.call_tool('fdb_apps', {})['platforms']), len(found))
        self.assertTrue(all(item['their_privacy_page'].startswith('https://') or item['letter'].startswith('letters') for item in fdb.apps(self.state)))
        target = Path(self.folder.name, 'list.json')
        with mock.patch.object(fdb, 'SOURCES', [dict(source, least=1, url='') for source in fdb.SOURCES]):
            report = fdb.write_list(target)
        self.assertTrue(report['new'] and all(name.endswith('(a platform, not a broker)') for name in report['new']))

    def test_an_id_demand_is_answered_once_then_gets_a_final_notice_then_the_regulator(self):
        request = self.sent_request('california')
        ref = request['ref']
        first = fdb.read_reply(self.state, ref, 'Please send a copy of your driver\'s license.')
        self.assertEqual(first['kind'], 'wants_id')
        self.assertIn('I do not agree to send one', first['answer']['body'])
        self.assertIn('11 CCR section 7026', first['answer']['body'])
        self.assertEqual(first['answer']['to'], 'privacy@broker1.example.com')
        second = fdb.read_reply(self.state, ref, 'We still require your photo ID.')
        self.assertEqual(second['answer']['kind'], 'final_notice')
        self.assertIn('I will file a complaint about this refusal with the California Privacy Protection Agency', second['answer']['body'])
        third = fdb.read_reply(self.state, ref, 'We still require your photo ID.')
        self.assertIsNone(third['answer'], 'the notice is never repeated')
        self.assertEqual(fdb.chase(self.state)['complaints'], [], 'not before the notice period ends')
        self.state['requests'][ref]['notice_due'] = fdb.now() - 1
        complaint = fdb.chase(self.state)['complaints'][0]
        self.assertEqual(complaint['regulator'], 'the California Privacy Protection Agency')
        self.assertIn('https://cppa.ca.gov/webapplications/complaint', complaint['how'])

    def test_a_request_with_no_law_behind_it_never_threatens_a_complaint(self):
        request = self.sent_request('other')
        fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        again = fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        self.assertIsNone(again['answer'])
        self.assertIn('No law backs this request', again['meaning'])

    def test_a_broker_that_insists_on_its_form_goes_to_the_forms_page_for_the_person_to_fill(self):
        request = self.sent_request()
        result = fdb.read_reply(self.state, request['ref'], 'Please submit your request through our privacy portal.')
        self.assertEqual(result['form'], 'https://broker1.example.com/privacy')
        self.assertIsNone(result['answer'])
        self.assertEqual(self.state['requests'][request['ref']]['state'], 'form')
        page = Path(fdb.write_forms_page(self.state)).read_text(encoding='utf-8')
        self.assertIn('href="https://broker1.example.com/privacy"', page)
        self.assertIn('data-copy="Avery Exampleton"', page)
        self.assertIn('do their CAPTCHA', page)
        self.assertEqual(fdb.mark_sent(self.state, [request['ref']]), [request['ref']])
        self.assertEqual(self.state['requests'][request['ref']]['state'], 'sent')
        # A form address that is not a plain web address is never offered.
        self.assertEqual(fdb.form_url({'rights_url': 'javascript:alert(1)'}), '')
        self.assertEqual(fdb.form_url({'rights_url': 'https://x.example.com/a b'}), '')
        # Brokers often register the address without https:// in front; that is still their page.
        self.assertEqual(fdb.form_url({'rights_url': 'www.example.com'}), 'https://www.example.com')
        self.assertEqual(fdb.form_url({'rights_url': 'example.com/privacy;'}), 'https://example.com/privacy')
        self.assertEqual(fdb.form_url({'rights_url': 'call us', 'website': 'https://example.com'}), 'https://example.com')
        self.assertEqual(fdb.form_url({'rights_url': 'call us on the phone', 'website': ''}), '')

    def test_done_and_no_record_close_the_request_and_quiet_brokers_get_one_reminder(self):
        self.person()
        a, b, c = fdb.prepare(self.state, 3)
        fdb.mark_sent(self.state, [a['ref'], b['ref'], c['ref']])
        fdb.read_reply(self.state, a['ref'], 'Your information has been deleted.')
        fdb.read_reply(self.state, b['ref'], 'We could not find any records matching your details.')
        self.assertEqual((a['state'], b['state']), ('done', 'no_record'))
        self.assertEqual(fdb.chase(self.state)['reminders'], [])
        c['due_at'] = fdb.now() - 1
        reminders = fdb.chase(self.state)['reminders']
        self.assertEqual([r['ref'] for r in reminders], [c['ref']])
        self.assertRegex(reminders[0]['body'], r'That was \d+ days ago and I have no answer')
        self.assertEqual(fdb.chase(self.state)['reminders'], [], 'one reminder, not a campaign')

    def test_the_send_page_needs_no_password_and_escapes_what_brokers_put_in_their_names(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'uk')
        fdb.add_broker(self.state, 'Bad <script>alert(1)</script> Broker', 'privacy@broker.example.com')
        fdb.prepare(self.state)
        page = Path(fdb.write_send_page(self.state)).read_text(encoding='utf-8')
        self.assertNotIn('<script>alert(1)', page)
        self.assertIn('href="mailto:privacy%40broker.example.com?subject=', page)
        self.assertIn('https://mail.google.com/mail/?view=cm', page)
        self.assertIn('Copy letter', page)
        self.assertIn('background:#fff;color:#000', page, 'readable in a dark-themed browser too')

    def test_free_mailboxes_are_recognised_and_sending_without_a_known_server_explains_itself(self):
        self.assertEqual(fdb.smtp_host({'email': 'someone@gmail.com'}), 'smtp.gmail.com')
        self.assertEqual(fdb.smtp_host({'email': 'someone@unknown.example.org'}), '')
        self.person()
        fdb.prepare(self.state, 1)
        with self.assertRaises(fdb.Oops) as caught:
            fdb.send_all(self.state)
        self.assertIn('app password', str(caught.exception))

    def mail_server(self, fail_after=None):
        """A stand-in for the mail provider: records what the tool does with it and sends nothing anywhere."""
        seen = {'messages': [], 'tls': None, 'login': None, 'host': None}

        class Server:
            def __init__(self, host, port, timeout=None):
                seen['host'] = (host, port)

            def __enter__(self):
                return self

            def __exit__(self, *problem):
                return False

            def starttls(self, context=None):
                seen['tls'] = context

            def login(self, user, password):
                seen['login'] = (user, password)

            def send_message(self, message):
                if fail_after is not None and len(seen['messages']) >= fail_after:
                    raise fdb.smtplib.SMTPServerDisconnected('connection lost')
                seen['messages'].append(message)

        return seen, mock.patch.object(fdb.smtplib, 'SMTP', Server), mock.patch.object(fdb.time, 'sleep', lambda seconds: None)

    def test_sending_goes_through_an_encrypted_checked_connection_and_records_each_letter(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', 'Sampleville', 'CA', 'USA', 'california')
        fdb.import_registry(self.state, REGISTRY)
        fdb.prepare(self.state, 3)
        seen, server, no_wait = self.mail_server()
        with server, no_wait:
            done = fdb.send_all(self.state, 20, 'app-password-for-test')
        self.assertEqual(seen['host'], ('smtp.gmail.com', 587))
        self.assertIsInstance(seen['tls'], ssl.SSLContext)
        self.assertEqual(seen['tls'].verify_mode, ssl.CERT_REQUIRED, 'the server is checked before the password is given')
        self.assertTrue(seen['tls'].check_hostname)
        self.assertEqual(seen['login'], ('avery@gmail.com', 'app-password-for-test'))
        self.assertEqual(len(seen['messages']), 3)
        first = seen['messages'][0]
        self.assertEqual(first['From'], 'avery@gmail.com')
        self.assertEqual(first['To'], 'privacy@broker1.example.com')
        self.assertIn('1798.105', first.get_content())
        self.assertEqual(len(done), 3)
        self.assertEqual({r['state'] for r in self.state['requests'].values()}, {'sent'})
        self.assertNotIn('app-password-for-test', Path(self.folder.name, 'state.json').read_text(encoding='utf-8'), 'the password is never saved')
        with server, no_wait:
            self.assertEqual(fdb.send_all(self.state), [], 'nothing is sent twice')

    def test_a_connection_lost_half_way_never_causes_a_second_copy(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', '', '', '', 'other')
        fdb.import_registry(self.state, REGISTRY)
        fdb.prepare(self.state, 5)
        seen, server, no_wait = self.mail_server(fail_after=2)
        with server, no_wait, self.assertRaises(fdb.Oops) as caught:
            fdb.send_all(self.state, 20, 'x')
        self.assertIn('2 sent and recorded', str(caught.exception))
        states = sorted(r['state'] for r in fdb.load()['requests'].values())
        self.assertEqual(states, ['draft'] * 3 + ['sent'] * 2, 'the two that went are saved as sent')
        again, server, no_wait = self.mail_server()
        with server, no_wait:
            fdb.send_all(self.state, 20, 'x')
        self.assertEqual(len(again['messages']), 3, 'only the three that never went are sent')
        self.assertEqual({m['To'] for m in again['messages']} & {m['To'] for m in seen['messages']}, set())

    def test_answers_reminders_and_notices_wait_on_the_send_page_and_go_out_with_send(self):
        request = self.sent_request('california')
        ref = request['ref']
        fdb.read_reply(self.state, ref, 'Please send a copy of your passport.')
        self.assertEqual([m['label'] for m in self.state['mail']], ['answer-wants_id'])
        page = Path(fdb.write_send_page(self.state)).read_text(encoding='utf-8')
        self.assertIn('answer wants id', page)
        self.assertIn('I do not agree to send one', page)
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', 'Sampleville', 'CA', 'USA', 'california')
        seen, server, no_wait = self.mail_server()
        with server, no_wait:
            done = fdb.send_all(self.state, 20, 'x')
        self.assertEqual(done, [ref + ' (answer-wants_id)'])
        self.assertEqual(self.state['mail'], [])
        self.assertTrue(seen['messages'][0]['Subject'].startswith('Re: '))
        # Marking a request as sent by hand clears its follow-ups too.
        fdb.read_reply(self.state, ref, 'We still need your passport.')
        self.assertEqual([m['label'] for m in self.state['mail']], ['final-notice'])
        fdb.mark_sent(self.state, [ref])
        self.assertEqual(self.state['mail'], [])

    def test_a_reply_finds_its_own_request_and_an_empty_paste_is_refused(self):
        request = self.sent_request()
        other = fdb.prepare(self.state, 1)[0]
        fdb.mark_sent(self.state, [other['ref']])
        text = 'Subject: RE: ' + request['subject'].upper() + '\n\nYour information has been deleted.'
        result = fdb.read_reply(self.state, '', text)
        self.assertEqual((result['ref'], result['kind']), (request['ref'], 'done'))
        self.assertEqual(other['state'], 'sent', 'the other request is untouched')
        with self.assertRaises(fdb.Oops) as caught:
            fdb.read_reply(self.state, '', 'Your information has been deleted.')
        self.assertIn('which request', str(caught.exception))
        with self.assertRaises(fdb.Oops):
            fdb.read_reply(self.state, other['ref'], '   \n')
        reply = Path(self.folder.name, 'reply.txt')
        reply.write_text('About ' + other['ref'] + ': we found no records matching your details.', encoding='utf-8')
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['reply', str(reply)]), 0, 'a file alone is enough')
        self.assertEqual(fdb.load()['requests'][other['ref']]['state'], 'no_record')

    def test_a_long_letter_never_rides_in_a_link_that_mail_programs_cut_short(self):
        profile = {'name': 'Alexandria Montgomery-Fitzgerald', 'email': 'alexandria.montgomery@example.com', 'city': 'Sault Ste. Marie', 'region': 'Ontario', 'country': 'Canada'}
        broker = {'name': 'Example Data Broker Holdings International LLC', 'email': 'privacy@broker.example.com'}
        for law in fdb.LAW_TEXT:
            subject, body = fdb.first_letter(profile, broker, law, 'req-1a2b3c4d')
            link, paste = fdb.mail_link(broker['email'], subject, body)
            self.assertLessEqual(len(link), fdb.MAILTO_LIMIT, law)
            self.assertEqual(paste, 'body=' not in link, law)
            self.assertIn(urllib.parse.quote(subject), link, law)
        link, paste = fdb.mail_link('p@b.example.com', 'Short', 'Short letter.')
        self.assertEqual((paste, 'body=Short%20letter.' in link), (False, True))
        self.person('canada_other')
        fdb.prepare(self.state, 1)
        self.assertIn('too long for some mail apps', Path(fdb.write_send_page(self.state)).read_text(encoding='utf-8'))

    def test_a_broker_that_never_answers_a_reminder_can_be_reported_too(self):
        request = self.sent_request('canada_other')
        request['due_at'] = fdb.now() - 1
        self.assertEqual(len(fdb.chase(self.state)['reminders']), 1)
        self.assertEqual([m['label'] for m in self.state['mail']], ['reminder'])
        self.assertEqual(fdb.chase(self.state)['complaints'], [], 'not straight after the reminder')
        request['reminded'] = fdb.now() - 15 * fdb.DAY
        complaint = fdb.chase(self.state)['complaints'][0]
        self.assertEqual(complaint['why'], 'never answered, even after a reminder')
        self.assertEqual(complaint['regulator'], 'the Office of the Privacy Commissioner of Canada')
        # With no law behind the request there is nobody to report to.
        state = {'profile': None, 'brokers': {}, 'requests': {}}
        fdb.set_profile(state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'other')
        fdb.add_broker(state, 'Example Broker', 'privacy@broker.example.com')
        quiet = fdb.prepare(state)[0]
        fdb.mark_sent(state, [quiet['ref']])
        quiet.update(due_at=fdb.now() - 40 * fdb.DAY, reminded=fdb.now() - 30 * fdb.DAY)
        self.assertEqual(fdb.chase(state)['complaints'], [])

    def test_without_a_connection_the_list_shipped_with_the_tool_is_used(self):
        if not fdb.BUNDLED_LIST.exists():
            self.skipTest('no bundled list yet')
        with mock.patch.object(fdb.urllib.request, 'urlopen', side_effect=OSError('offline')):
            counts = fdb.load_brokers(self.state)
        self.assertEqual(counts['from'], 'the list shipped with this tool')
        self.assertGreater(len(self.state['brokers']), 100)

    def test_an_ai_cannot_send_without_the_persons_app_password(self):
        self.person()
        fdb.prepare(self.state, 1)
        fdb.save(self.state)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_send', 'arguments': {}}})['result']
        self.assertTrue(result['isError'])
        self.assertIn('only the person can create', result['content'][0]['text'])
        self.assertEqual({r['state'] for r in fdb.load()['requests'].values()}, {'draft'})

    def test_a_link_to_click_is_explained_and_never_followed_or_answered(self):
        request = self.sent_request()
        result = fdb.read_reply(self.state, request['ref'], 'Please click the link below to verify your email address.')
        self.assertEqual(result['kind'], 'click_link')
        self.assertIsNone(result['answer'])
        self.assertIn('never clicks links', result['meaning'])
        self.assertEqual(self.state['requests'][request['ref']]['state'], 'sent', 'the request stays open')

    def test_setup_asks_again_when_someone_says_they_live_everywhere(self):
        answers = iter(['Avery Exampleton', 'avery@example.com', '', '', '', '', 'everywhere', 'the moon', '4'])
        shown = io.StringIO()
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(shown):
            fdb.do_setup(self.state)
        self.assertEqual(self.state['profile']['place'], 'canada_other')
        self.assertEqual(self.state['profile']['name'], 'Avery Exampleton', 'nothing they typed was thrown away')
        self.assertIn('Pick one number from the list', shown.getvalue())
        # A bad name keeps the other answers and asks again.
        answers = iter(['Avery', 'avery@example.com', '', '', '', '', '8', 'Avery Exampleton', '', '', '', '', '', ''])
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(io.StringIO()):
            fdb.do_setup(self.state)
        self.assertEqual((self.state['profile']['name'], self.state['profile']['place']), ('Avery Exampleton', 'other'))

    def test_nothing_ends_in_a_stack_trace(self):
        def run(argv, typed=()):
            answers, shown = iter(typed), io.StringIO()

            def typing(prompt=''):
                try:
                    return next(answers)
                except StopIteration:
                    raise EOFError
            with mock.patch('builtins.input', typing), contextlib.redirect_stdout(shown):
                code = fdb.main(argv)
            return code, shown.getvalue()

        self.assertEqual(run([], ['9', 'x'])[0], None, 'the menu ends quietly when input ends')
        code, shown = run(['setup'], ['Avery Exampleton'])
        self.assertEqual(code, 130)
        self.assertIn('Stopped. Nothing was lost.', shown)
        self.assertEqual(run(['letters'])[0], 1, 'a command before setup explains itself')
        self.assertIn('app password, not your normal one', fdb.explain(fdb.smtplib.SMTPAuthenticationError(535, b'no')))

    def test_a_console_that_cannot_print_a_broker_name_does_not_crash(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'other')
        fdb.add_broker(self.state, 'Caf\u00e9 Data \u2019Broker\u2019', 'privacy@broker.example.com')
        fdb.save(self.state)
        plain = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        with mock.patch.object(fdb.sys, 'stdout', plain):
            self.assertEqual(fdb.main(['letters']), 0)

    def test_state_survives_a_restart_and_is_one_plain_file(self):
        self.sent_request()
        fdb.save(self.state)
        again = fdb.load()
        self.assertEqual(again, self.state)
        self.assertEqual(fdb.status(again)['by_state'], {'sent, waiting': 1})
        self.assertEqual([p.name for p in Path(self.folder.name).iterdir() if p.is_file()], ['state.json'])

    def test_an_ai_can_run_the_whole_thing_over_mcp(self):
        def rpc(method, params=None, ident=1):
            return fdb.mcp_reply({'jsonrpc': '2.0', 'id': ident, 'method': method, **({'params': params} if params else {})})

        def call(tool, **args):
            result = rpc('tools/call', {'name': tool, 'arguments': args})['result']
            return result['isError'], result['content'][0]['text']

        hello = rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '0'}})['result']
        self.assertEqual(hello['protocolVersion'], '2025-06-18')
        self.assertEqual(hello['serverInfo']['name'], 'fuck_data_brokers')
        self.assertIsNone(fdb.mcp_reply({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))
        tools = rpc('tools/list')['result']['tools']
        self.assertEqual([t['name'] for t in tools], [t[0] for t in fdb.TOOLS])
        for tool in tools:
            self.assertEqual(tool['inputSchema']['type'], 'object')
        self.assertEqual(rpc('nope')['error']['code'], -32601)
        failed, text = call('fdb_write_letters')
        self.assertTrue(failed)
        self.assertIn('setup', text)
        failed, _ = call('fdb_setup', name='Avery Exampleton', email='avery@example.com', place='canada_other')
        self.assertFalse(failed)
        failed, _ = call('fdb_add_broker', name='Example Broker', email='privacy@broker.example.com')
        self.assertFalse(failed)
        failed, text = call('fdb_write_letters')
        letters = json.loads(text)
        self.assertEqual(letters['written'], 1)
        self.assertTrue(Path(letters['send_page']).exists())
        ref = letters['letters'][0]['ref']
        self.assertEqual(json.loads(call('fdb_mark_sent', refs='all')[1])['marked_sent'], [ref])
        failed, text = call('fdb_read_reply', ref=ref, text='We are unable to process your request.')
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)['kind'], 'refused')
        self.assertEqual(json.loads(call('fdb_status')[1])['requests'], 1)
        self.assertTrue(call('fdb_read_reply', ref='req-nope', text='x')[0])

    def test_the_page_does_everything_the_menu_does_and_never_keeps_the_password(self):
        with self.assertRaisesRegex(fdb.Oops, 'who you are'):
            fdb.gui_call('fdb_write_letters', {})
        self.assertIsNone(fdb.gui_call('overview', {})['profile'], 'a first visit shows an empty page, not an error')
        fdb.gui_call('fdb_setup', {'name': 'Avery Exampleton', 'email': 'avery@gmail.com', 'city': 'Sampleville', 'region': 'CA', 'country': 'USA', 'place': 'california'})
        state = fdb.load()
        fdb.import_registry(state, REGISTRY)
        fdb.save(state)
        self.assertEqual(fdb.gui_call('fdb_write_letters', {'limit': '3'})['written'], 3)
        seen = fdb.gui_call('overview', {})
        self.assertEqual(len(seen['to_send']), 3)
        self.assertTrue(seen['smtp_ready'])
        self.assertTrue(all(item['mailto'].startswith('mailto:') and item['gmail'].startswith('https://mail.google.com/') for item in seen['to_send']))
        self.assertEqual([row['words'] for row in seen['requests']], ['letter written, not sent'] * 3)
        with self.assertRaisesRegex(fdb.Oops, 'app password'):
            fdb.gui_call('send', {'password': ''})
        with self.assertRaisesRegex(fdb.Oops, 'Unknown'):
            fdb.gui_call('fdb_nope', {})
        mail, server, no_wait = self.mail_server()
        with server, no_wait:
            self.assertEqual(len(fdb.gui_call('send', {'password': 'app-password-for-test', 'limit': '2'})['sent']), 2)
        self.assertEqual(mail['login'], ('avery@gmail.com', 'app-password-for-test'))
        self.assertNotIn('app-password-for-test', Path(self.folder.name, 'state.json').read_text(encoding='utf-8'), 'the password is never saved')
        seen = fdb.gui_call('overview', {})
        self.assertEqual(len(seen['to_send']), 1)
        ref = next(row['ref'] for row in seen['requests'] if row['state'] == 'sent')
        reply = fdb.gui_call('fdb_read_reply', {'ref': ref, 'text': 'Please send a copy of your passport.'})
        self.assertEqual(reply['kind'], 'wants_id')
        self.assertEqual(len(fdb.gui_call('overview', {})['to_send']), 2, 'the answer waits on the page, ready to send')
        fdb.gui_call('fdb_read_reply', {'ref': ref, 'text': 'Please provide additional information to verify you.'})
        answers = [item for item in fdb.gui_call('overview', {})['to_send'] if item['ref'] == ref]
        self.assertEqual(len(answers), 2)
        self.assertEqual(fdb.gui_call('sent', {'ref': ref, 'label': answers[0]['label']})['marked_sent'], [ref])
        self.assertEqual([item['label'] for item in fdb.gui_call('overview', {})['to_send'] if item['ref'] == ref], [answers[1]['label']], 'only the email you sent leaves the queue')
        fdb.gui_call('fdb_setup', {'name': 'Avery Exampleton', 'email': 'avery@example.com', 'place': 'other'})
        self.assertEqual([fdb.gui_call('overview', {})[key] for key in ('smtp_ready', 'imap_ready')], [False, False])
        with mock.patch.dict(os.environ, {'FDB_IMAP_HOST': 'imap.example.com'}):
            self.assertEqual([fdb.gui_call('overview', {})[key] for key in ('smtp_ready', 'imap_ready')], [False, True], 'a mailbox can be read without sending from here')

    def test_only_the_page_this_tool_opened_can_use_it(self):
        import http.client
        import threading
        server = fdb.gui_server()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], '127.0.0.1', 'nothing outside this computer can reach it')
        port, key = server.server_port, server.key
        host = '127.0.0.1:' + str(port)

        def ask(method, path, body=None, **headers):
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            connection.putrequest(method, path, skip_host=True)
            for name, value in dict({'Host': host}, **headers).items():
                connection.putheader(name.replace('_', '-'), value)
            data = json.dumps(body).encode() if body is not None else b''
            if body is not None:
                connection.putheader('Content-Length', str(len(data)))
            connection.endheaders(data)
            answer = connection.getresponse()
            out = (answer.status, dict(answer.getheaders()), answer.read().decode('utf-8'))
            connection.close()
            return out

        self.assertEqual(ask('GET', '/')[0], 403, 'no key, no page')
        self.assertEqual(ask('GET', '/?key=wrong')[0], 403)
        code, headers, _ = ask('GET', '/?key=' + key)
        self.assertEqual((code, headers['Location']), (303, '/'), 'the key leaves the address bar at once')
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Strict', headers['Set-Cookie'])
        cookie = headers['Set-Cookie'].split(';')[0]
        code, headers, page = ask('GET', '/', Cookie=cookie)
        self.assertEqual(code, 200)
        self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertIn(key, page)
        self.assertNotIn('innerHTML', page, 'what brokers write is shown as text, never run as HTML')
        self.assertEqual(ask('GET', '/', Cookie=cookie, Host='evil.example.com:' + str(port))[0], 403, 'a website that points its own name at this computer gets nothing')
        json_key = {'Content_Type': 'application/json', 'X_FDB_Key': key}
        code, _, text = ask('POST', '/api/overview', {}, **json_key)
        self.assertEqual(code, 200)
        self.assertIn('places', json.loads(text))
        self.assertEqual(ask('POST', '/api/overview', {}, Content_Type='application/json')[0], 403, 'no key, no action')
        self.assertEqual(ask('POST', '/api/overview', {}, **dict(json_key, Content_Type='text/plain'))[0], 403, 'a plain form from another site cannot pass')
        self.assertEqual(ask('POST', '/api/overview', {}, Origin='https://evil.example.com', **json_key)[0], 403)
        self.assertEqual(ask('POST', '/api/overview', {}, Origin='http://' + host, **json_key)[0], 200)
        code, _, text = ask('POST', '/api/fdb_write_letters', {}, **json_key)
        self.assertEqual(code, 400)
        self.assertIn('who you are', json.loads(text)['error'], 'a problem is explained, the server stays up')
        self.assertEqual(ask('POST', '/api/overview', [1], **json_key)[0], 400)

    def test_you_check_people_search_sites_yourself_and_the_tool_only_gives_links(self):
        with self.assertRaisesRegex(fdb.Oops, 'who you are'):
            fdb.people_search(self.state)
        fdb.set_profile(self.state, 'Avery Q. Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'other')
        sites = fdb.people_search(self.state)
        self.assertEqual(len(sites), len(fdb.PEOPLE_SEARCH))
        self.assertEqual({site['status'] for site in sites}, {'unchecked'})
        for site in sites:
            for link in (site['site'], site['search'], site['opt_out']):
                self.assertTrue(link == '' or link.startswith('https://'), link)
            self.assertNotIn('Sampleville', site['search'], 'a search link carries the name and nothing else')
            self.assertNotIn('example.com', site['search'].replace(site['site'], ''))
        self.assertEqual(next(site for site in sites if site['key'] == 'spokeo')['search'], 'https://www.spokeo.com/Avery-Exampleton')
        self.assertEqual(fdb.mark_listed(self.state, 'Spokeo', 'found')['words'], 'found me')
        fdb.mark_listed(self.state, 'whitepages', 'not_found')
        fdb.mark_listed(self.state, 'radaris', 'removal')
        with self.assertRaises(fdb.Oops):
            fdb.mark_listed(self.state, 'nowhere', 'found')
        with self.assertRaises(fdb.Oops):
            fdb.mark_listed(self.state, 'spokeo', 'maybe')
        self.assertEqual(fdb.status(self.state)['people_search'], {'not checked': len(sites) - 3, 'found me': 1, 'not found': 1, 'removal asked': 1})
        fdb.mark_listed(self.state, 'radaris', 'unchecked')
        self.assertNotIn('radaris', self.state['listed'])
        fdb.save(self.state)
        listed = fdb.gui_call('overview', {})['listed']
        self.assertEqual({site['key']: site['status'] for site in listed if site['status'] != 'unchecked'}, {'spokeo': 'found', 'whitepages': 'not_found'})
        self.assertEqual(fdb.gui_call('fdb_mark_listed', {'site': 'spokeo', 'status': 'removal'})['status'], 'removal')
        self.assertEqual(len(fdb.call_tool('fdb_people_search', {})['sites']), len(sites))

    def test_the_bundled_list_if_present_is_real_and_credited(self):
        if not fdb.BUNDLED_LIST.exists():
            self.skipTest('no bundled list yet')
        bundled = json.loads(fdb.BUNDLED_LIST.read_text(encoding='utf-8'))
        self.assertEqual(sorted(bundled['sources']), sorted(source['key'] for source in fdb.SOURCES))
        for source in fdb.SOURCES:
            self.assertIn(source['name'], bundled['credit'])
            self.assertEqual(bundled['sources'][source['key']]['url'], source['url'])
            if not source['url']:
                self.assertRegex(bundled['sources'][source['key']]['captured'], r'^\d{4}-\d\d-\d\d$', 'a hand-refreshed registry says when it was taken')
        self.assertGreater(len(fdb.usable(bundled['brokers'])), 100)
        for key, broker in bundled['brokers'].items():
            self.assertRegex(key, r'^(ca-\d+|or-[a-z]+-\d+|tx-\d+|more-[a-z0-9-]+|app-[a-z0-9-]+)$')
            self.assertEqual(sorted(k for k in broker if k not in ('same_as', 'delete_url', 'export_url')), ['email', 'name', 'rights_url', 'source', 'website'])
            if 'same_as' in broker:
                self.assertIn(broker['same_as'], bundled['brokers'])
                self.assertNotIn('same_as', bundled['brokers'][broker['same_as']], 'a duplicate points at a real entry, never at another duplicate')

    def test_only_a_registry_whose_website_allows_it_is_fetched_by_the_program(self):
        allowed = [source['key'] for source in fdb.SOURCES if source['url']]
        self.assertEqual(allowed, ['ca'], 'Oregon forbids automated fetching and Texas has no file to fetch; a person downloads those')
        calls = []

        def fetcher(url, known=None):
            calls.append(url)
            return REGISTRY, {}

        with mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            fdb.gather(None, fetcher)
        self.assertEqual(calls, [fdb.REGISTRY_URL])

    def gathered(self, texts, old=None, least=1):
        """Build the list from test text: California through the downloader, the others from files as a person would supply them."""
        calls, files = [], {}
        for key, text in texts.items():
            if key != 'ca' and isinstance(text, str):
                file = Path(self.folder.name, key + '.csv')
                file.write_text(text, encoding='utf-8')
                files[key] = str(file)

        def fetcher(url, known=None):
            calls.append((url, known))
            text = texts.get('ca')
            if isinstance(text, Exception):
                raise text
            if text is None:
                return None, known
            return text, {'etag': '"v-ca"', 'last_modified': ''}

        with mock.patch.object(fdb, 'SOURCES', [dict(source, least=least) for source in fdb.SOURCES]), mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            data, problems = fdb.gather(old, fetcher, files=files)
        self.calls = calls
        return data, problems

    def test_oregon_and_texas_are_read_and_a_company_listed_twice_is_written_to_once(self):
        found = fdb.read_oregon(OREGON)
        self.assertEqual(sorted(found), ['or-data-00009', 'or-data-00010', 'or-data-00011'])
        self.assertEqual(found['or-data-00009'], {'name': 'Example Broker 7 LLC', 'email': 'optout@broker7.example.com', 'website': 'broker7.example.com',
                                                  'rights_url': 'https://broker7.example.com/dont_sell', 'source': 'oregon registry'})
        self.assertEqual(found['or-data-00011']['email'], '', 'a broker with no email is kept; its form page is its route')
        texas = fdb.read_texas(TEXAS)
        self.assertEqual(sorted(texas), ['tx-20240001', 'tx-20240002'])
        self.assertEqual(texas['tx-20240002'], {'name': 'Texas Only Broker LLC', 'email': 'privacy@texasonly.example.com', 'website': 'www.texasonly.example.com',
                                                'rights_url': 'https://texasonly.example.com/optout', 'source': 'texas registry'})
        for reader in (fdb.read_oregon, fdb.read_texas):
            with self.assertRaises(fdb.Oops):
                reader('Wrong,Columns\n1,2\n')
        self.assertEqual(fdb.name_key('Example Broker 7, Inc. d/b/a Seven'), fdb.name_key('EXAMPLE BROKER 7 LLC'))
        self.assertNotEqual(fdb.name_key('Example Broker 7'), fdb.name_key('Example Broker 70'))
        data, problems = self.gathered({'ca': REGISTRY, 'or': OREGON, 'tx': TEXAS})
        self.assertEqual(problems, [])
        self.assertEqual(data['brokers']['or-data-00009']['same_as'], 'ca-7', 'California listed it first')
        self.assertEqual(data['brokers']['tx-20240001']['same_as'], 'or-data-00010', 'Oregon listed it before Texas')
        self.assertNotIn('same_as', data['brokers']['ca-7'])
        self.assertEqual(len(fdb.usable(data['brokers'])), 33, '30 from California, 2 only Oregon has, 1 only Texas has')
        self.assertRegex(data['sources']['or']['captured'], r'^\d{4}-\d\d-\d\d$')

    def test_a_registry_that_is_down_or_nearly_empty_keeps_the_brokers_it_had(self):
        good, _ = self.gathered({'ca': REGISTRY, 'or': OREGON, 'tx': TEXAS})
        down, problems = self.gathered({'ca': OSError('connection refused')}, good)
        self.assertEqual(len(problems), 1)
        self.assertIn('California', problems[0])
        self.assertEqual(down['brokers'], good['brokers'], 'nothing was lost')
        one = '\n'.join(REGISTRY.split('\n')[:2]) + '\n1,Only One,,https://one.example.com,p@one.example.com,US,https://one.example.com/p\n'  # the header spans two lines
        shrunk, problems = self.gathered({'ca': one}, good, least=3)
        self.assertIn('only 1 brokers', problems[0])
        self.assertEqual(shrunk['brokers'], good['brokers'], 'a registry that suddenly lists one broker is not believed')
        # A hand-supplied file that is nearly empty is not believed either.
        thin, problems = self.gathered({'ca': REGISTRY, 'or': OREGON.split('\n')[0] + '\n'}, good, least=2)
        self.assertIn('Oregon', problems[0])
        self.assertEqual(thin['brokers'], good['brokers'])
        # An unchanged registry is not downloaded again, and its brokers stay. The others are left as they were.
        same, problems = self.gathered({'ca': None}, good)
        self.assertEqual((problems, same['brokers']), ([], good['brokers']))
        self.assertEqual([known['etag'] for _, known in self.calls], ['"v-ca"'], 'the request says what we already have')
        self.assertEqual(same['sources']['or']['captured'], good['sources']['or']['captured'])

    def test_the_list_file_reports_exactly_which_brokers_are_new_or_gone(self):
        target, oregon = Path(self.folder.name, 'list.json'), Path(self.folder.name, 'oregon.csv')
        oregon.write_text(OREGON, encoding='utf-8')
        with mock.patch.object(fdb, 'fetch', lambda url, known=None: (REGISTRY, {'etag': '', 'last_modified': ''})), \
                mock.patch.object(fdb, 'SOURCES', [dict(source, least=1) for source in fdb.SOURCES]), mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            first = fdb.write_list(target, {'or': str(oregon)})
            self.assertEqual((first['brokers'], len(first['new']), first['gone'], first['listed_twice']), (32, 32, [], 1))
            before = target.read_bytes()
            second = fdb.write_list(target)
            self.assertEqual((second['new'], second['gone'], second['line']), ([], [], 'Broker list: 32 brokers'))
            self.assertEqual(target.read_bytes(), before, 'an unchanged registry leaves the file byte for byte the same')
            oregon.write_text(OREGON.replace('"DATA-00010","Brand New Broker LLC"', '"DATA-00012","Newest Broker Inc"'), encoding='utf-8')
            third = fdb.write_list(target, {'or': str(oregon)})
            self.assertEqual((third['new'], third['gone'], third['line']), (['Newest Broker Inc'], ['Brand New Broker LLC'], 'Broker list: 32 brokers, 1 new, 1 gone'))
        self.assertNotIn(b'\r\n', target.read_bytes())
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['update-list', str(target), '--from', 'zz=nope.csv']), 1)
        self.assertIn('one of: ca, or, tx', shown.getvalue())

    def test_a_reported_broker_needs_a_name_a_way_to_reach_it_and_evidence(self):
        more = Path(self.folder.name, 'more.json')
        more.write_text(json.dumps({'brokers': [
            {'name': 'Reported Broker Ltd', 'email': 'privacy@reported.example.com', 'website': 'reported.example.com', 'evidence': 'https://news.example.org/reported-sells-data'},
            {'name': 'No Evidence Inc', 'email': 'privacy@noevidence.example.com'},
            {'name': 'No Contact Inc', 'evidence': 'https://news.example.org/x'},
            {'name': 'Example Broker 7', 'email': 'privacy@other.example.com', 'evidence': 'https://news.example.org/y'},
        ]}), encoding='utf-8')
        with mock.patch.object(fdb, 'MORE_LIST', more):
            self.assertEqual(sorted(fdb.read_more()), ['more-example-broker-7', 'more-reported-broker'])
            with mock.patch.object(fdb, 'SOURCES', [dict(source, least=1) for source in fdb.SOURCES]):
                data, _ = fdb.gather(None, lambda url, known=None: (REGISTRY, {}))
        self.assertEqual(data['brokers']['more-reported-broker']['source'], 'reported, with evidence')
        self.assertEqual(data['brokers']['more-example-broker-7']['same_as'], 'ca-7', 'a report never overrides an official registry')


    def test_you_choose_who_gets_a_letter(self):
        self.person()
        found = fdb.find_brokers(self.state, 'broker 1')
        self.assertEqual(found['matching'], 11, 'Example Broker 1 and 10 to 19')
        self.assertEqual({b['status'] for b in found['brokers']}, {'not asked yet'})
        self.assertEqual(fdb.find_brokers(self.state)['matching'], 30)
        only = fdb.prepare(self.state, 100, 'BROKER 2')
        self.assertEqual(len(only), 11, 'only names containing the text, whatever the case')
        self.assertTrue(all('Example Broker 2' in self.state['brokers'][r['broker']]['name'] for r in only))
        # Skipping leaves brokers out for good and throws away an unsent letter for them.
        skipped = fdb.skip_brokers(self.state, 'broker 2')
        self.assertEqual(len(skipped['brokers']), 11)
        self.assertEqual(len(self.state['requests']), 0, 'the unsent letters are gone')
        rest = fdb.prepare(self.state, 100)
        self.assertEqual(len(rest), 19)
        self.assertFalse(any('Example Broker 2' in self.state['brokers'][r['broker']]['name'] for r in rest))
        self.assertEqual(fdb.find_brokers(self.state, 'broker 20')['brokers'][0]['status'], 'skipped by you')
        # A letter already sent is never thrown away by skipping.
        fdb.mark_sent(self.state, [rest[0]['ref']])
        fdb.skip_brokers(self.state, self.state['brokers'][rest[0]['broker']]['name'])
        self.assertIn(rest[0]['ref'], self.state['requests'])
        fdb.skip_brokers(self.state, 'broker 2', undo=True)
        self.assertEqual(len(fdb.prepare(self.state, 100)), 11, 'put back, they get letters again')
        with self.assertRaises(fdb.Oops):
            fdb.skip_brokers(self.state, '  ')

    def test_a_form_that_demands_id_is_not_the_end_of_the_request(self):
        # 1. They already had the request by email and sent you to a form that wants ID: the demand is answered.
        request = self.sent_request('california')
        fdb.read_reply(self.state, request['ref'], 'Please submit your request through our privacy portal.')
        self.assertEqual(request['state'], 'form')
        result = fdb.form_demands_id(self.state, request['ref'])
        self.assertEqual(result['kind'], 'wants_id')
        self.assertIn('I do not agree to send one', result['answer']['body'])
        self.assertEqual(request['state'], 'answered')
        self.assertEqual([m['label'] for m in self.state['mail']], ['answer-wants_id'])
        # 2. A broker that also has an email address, and whose form was never submitted: the letter goes by email and says why.
        self.state['brokers']['me-both'] = {'name': 'Both Ways Broker', 'email': 'privacy@both.example.com', 'website': 'both.example.com', 'rights_url': 'both.example.com/privacy', 'source': 'added by you'}
        ref = fdb.new_ref()
        self.state['requests'][ref] = {'ref': ref, 'broker': 'me-both', 'law': 'ccpa', 'state': 'draft', 'via': 'form', 'subject': 'x', 'body': 'x', 'sent_at': 0, 'due_at': 0, 'answers': []}
        result = fdb.form_demands_id(self.state, ref)
        moved = self.state['requests'][ref]
        self.assertEqual((moved['state'], 'via' in moved), ('draft', False))
        self.assertIn('will not accept this request without a government identity document', moved['body'])
        self.assertIn('1798.105', moved['body'])
        self.assertIn(ref, [item['ref'] for item in fdb.unsent(self.state)], 'it is on the send page now')
        self.assertIn('send page', result['meaning'])
        # 3. No email anywhere and the only form wants ID: that is a refusal, and the regulator is next.
        self.state['brokers']['me-wall'] = {'name': 'Form Only Broker', 'email': '', 'website': 'wall.example.com', 'rights_url': '', 'source': 'added by you'}
        wall = fdb.prepare_forms(self.state, 5)[0]
        result = fdb.form_demands_id(self.state, wall['ref'])
        self.assertEqual(wall['state'], 'id_wall')
        self.assertIn('Complain to the California Privacy Protection Agency', result['meaning'])
        complaints = [c for c in fdb.chase(self.state)['complaints'] if c['ref'] == wall['ref']]
        self.assertEqual(complaints[0]['why'], 'takes requests only through a form that demands an identity document')
        self.assertIn('screenshot of the form', complaints[0]['include'])
        self.assertIn('their only form demands ID', fdb.status(self.state)['by_state'])
        # A request that is not on a form cannot be marked this way.
        other = fdb.prepare(self.state, 1)[0]
        with self.assertRaises(fdb.Oops):
            fdb.form_demands_id(self.state, other['ref'])
        with self.assertRaises(fdb.Oops):
            fdb.form_demands_id(self.state, 'req-nope')

    def test_the_new_choices_work_from_the_command_line_and_for_an_ai(self):
        self.person()
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['find', 'broker 7']), 0)
            self.assertEqual(fdb.main(['skip', 'broker 7']), 0)
            self.assertEqual(fdb.main(['letters', '--limit', '50', '--match', 'broker']), 0)
            self.assertEqual(fdb.main(['skip', 'broker 7', '--undo']), 0)
        text = shown.getvalue()
        self.assertIn('Example Broker 7  <privacy@broker7.example.com>  not asked yet', text)
        self.assertIn('Skipping 1 brokers: Example Broker 7', text)
        self.assertIn('Wrote 29 letters', text)
        self.assertIn('your name, your email address and your city', text)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_find_brokers', 'arguments': {'text': 'broker 7'}}})['result']
        self.assertFalse(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['brokers'][0]['status'], 'not asked yet')
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'fdb_form_demands_id', 'arguments': {'ref': 'req-nope'}}})['result']
        self.assertTrue(result['isError'])

    def test_brazil_gets_its_own_law_and_no_deadline_is_claimed_that_the_law_does_not_set(self):
        self.assertEqual(fdb.PLACES['brazil'], ('Brazil', 'lgpd'))
        self.assertEqual(list(fdb.PLACES)[-1], 'other', 'the catch-all stays last')
        request = self.sent_request('brazil')
        for words in ('item IV', 'item VI', 'item IX', 'item VII', 'paragraph 2 of Article 18'):
            self.assertIn(words, request['body'])
        self.assertNotRegex(request['body'], r'within \d+ days|fifteen days|15 days', 'the law fixes no time for deletion, so the letter claims none')
        fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        notice = fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')['answer']
        self.assertIn('Autoridade Nacional de Proteção de Dados (ANPD)', notice['body'])
        self.assertIn('gov.br/anpd', fdb.REGULATOR['lgpd'][1])
        self.assertIn('edpb.europa.eu', fdb.REGULATOR['gdpr'][1])

    def test_a_californian_is_told_about_the_states_own_service(self):
        answers = iter(['Avery Exampleton', 'avery@example.com', '', '', '', '', '1'])
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(io.StringIO()) as shown:
            fdb.do_setup(self.state)
        self.assertIn('https://privacy.ca.gov/drop/', shown.getvalue())
        self.assertIn('every 45 days', shown.getvalue())
        answers = iter(['Avery Exampleton', 'avery@example.com', 'avery.other@example.com', '', '', '', '6'])
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(io.StringIO()) as shown:
            fdb.do_setup(self.state)
        self.assertNotIn('DROP', shown.getvalue())
        self.assertEqual(self.state['profile']['email2'], 'avery.other@example.com')
        self.assertIn('both email addresses', shown.getvalue())
        fdb.save(self.state)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_setup', 'arguments': {'name': 'Avery Exampleton', 'email': 'avery@example.com', 'place': 'california'}}})['result']
        self.assertIn('privacy.ca.gov/drop', result['content'][0]['text'])

    def test_one_command_does_the_whole_routine_and_can_run_again_and_again(self):
        self.person('california')
        fdb.save(self.state)
        offline = mock.patch.object(fdb.urllib.request, 'urlopen', side_effect=OSError('offline'))
        with offline, mock.patch.object(fdb, 'BUNDLED_LIST', Path(self.folder.name, 'none.json')):
            first = fdb.routine(self.state, 5)
            self.assertEqual((first['letters_written'], first['waiting_to_send'], first['sent']), (5, 5, []))
            self.assertIn('not refreshed', first['notes'][0], 'a list that cannot be refreshed does not stop the run')
            self.assertTrue(Path(first['send_page']).exists() and Path(first['forms_page']).exists())
            again = fdb.routine(self.state, 5)
            self.assertEqual(again['letters_written'], 5, 'the next five brokers, never the same ones')
            self.assertEqual(len({r['broker'] for r in self.state['requests'].values()}), 10)
            # A late broker gets its reminder on the next run, once.
            ref = next(iter(self.state['requests']))
            fdb.mark_sent(self.state, [ref])
            self.state['requests'][ref]['due_at'] = fdb.now() - 1
            self.assertEqual(fdb.routine(self.state, 0)['reminders_written'], 1)
            self.assertEqual(fdb.routine(self.state, 0)['reminders_written'], 0)
            # Asked to send with no password set: nothing goes out, and it says why.
            quiet = fdb.routine(self.state, 0, send=True)
            self.assertEqual(quiet['sent'], [])
            self.assertIn('Nothing was sent', quiet['notes'][-1])
            # With the password set, it sends and records.
            fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', 'Sampleville', 'CA', 'USA', 'california')
            seen, server, no_wait = self.mail_server()
            with server, no_wait, mock.patch.dict(os.environ, {'FDB_SMTP_PASS': 'app-password-for-test'}):
                sent = fdb.routine(self.state, 0, send=True)
            self.assertEqual(len(sent['sent']), len(seen['messages']))
            self.assertGreater(len(seen['messages']), 0)
            self.assertEqual(sent['waiting_to_send'], 0)
            fdb.save(self.state)
            with contextlib.redirect_stdout(io.StringIO()) as shown:
                self.assertEqual(fdb.main(['auto', '--limit', '2']), 0)
        self.assertIn('Letters written:         2', shown.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            os.environ['FDB_HOME'] = tempfile.mkdtemp(dir=self.folder.name)
            self.assertEqual(fdb.main(['auto']), 1, 'before setup it explains itself')
        self.assertIn('setup', shown.getvalue())

    def repository_files(self):
        root = Path(fdb.__file__).resolve().parent
        try:
            listed = subprocess.run(['git', 'ls-files'], cwd=root, capture_output=True, text=True, timeout=30)
            names = [name for name in listed.stdout.splitlines() if name] if listed.returncode == 0 else []
        except (OSError, subprocess.SubprocessError):
            names = []
        if not names:  # not a git checkout: look at everything that is not obviously local
            names = [str(p.relative_to(root)).replace(os.sep, '/') for p in root.rglob('*') if p.is_file() and '.git/' not in str(p).replace(os.sep, '/') + '/' and '__pycache__' not in p.parts]
        return root, names

    def test_half_done_is_not_done(self):
        for text in ('We have opted you out of sale; however your data has not been deleted.',
                     'Your opt-out has been processed. Your information cannot be deleted because we are required to keep it.',
                     'We have suppressed your profile, but it was not removed from our archive.',
                     'We cannot delete your data, but we have opted you out.'):
            self.assertNotEqual(fdb.classify(text), 'done', text)
        for text in ('Your personal information has been deleted from our systems.', 'We have removed your listing and it will not be sold.',
                     'Your personal information has been deleted. Please do not delete this confirmation email.',
                     'Your personal information has been deleted. If any data cannot be deleted, we will notify you.'):
            self.assertEqual(fdb.classify(text), 'done', text)

    def test_a_platform_is_named_in_full_not_by_a_piece_of_its_name(self):
        for want, name in (('zoom', 'Zoom'), ('ZOOM', 'Zoom'), ('twitter', 'X (Twitter)'), ('x', 'X (Twitter)'), ('shopify', 'Shop (Shopify)'), ('link', 'Stripe and Link'), ('booking.com', 'Booking.com'), ('Cash App', 'Cash App')):
            self.assertTrue(fdb.names_platform(want, name), want)
        for want, name in (('zoominfo', 'Zoom'), ('zoo', 'Zoom'), ('app', 'Cash App'), ('a', 'Adobe'), ('', 'Zoom'), ('goo', 'Google')):
            self.assertFalse(fdb.names_platform(want, name), want)
        self.person('eu')
        fdb.take(self.state, {'app-zoom': {'name': 'Zoom', 'email': 'privacy@zoom.example', 'website': '', 'rights_url': '', 'source': 'platform'},
                              'ca-9001': {'name': 'ZoomInfo Technologies LLC', 'email': 'privacy@zoominfo.example', 'website': '', 'rights_url': '', 'source': 'california registry'}})
        self.assertEqual([r['broker'] for r in fdb.prepare(self.state, 5, 'zoominfo')], ['ca-9001'], 'asking for the broker never writes to the platform')
        self.assertEqual([r['broker'] for r in fdb.prepare(self.state, 5, 'zoom')], ['app-zoom'])

    @unittest.skipIf(os.name == 'nt', 'Windows has its own folder rights')
    def test_letters_on_disk_are_readable_only_by_you(self):
        self.person('eu')
        fdb.take(self.state, {'ca-9002': {'name': 'Some Broker', 'email': 'privacy@broker.example', 'website': '', 'rights_url': '', 'source': 'california registry'}})
        made = fdb.prepare(self.state, 5)
        page = fdb.write_send_page(self.state)
        fdb.save(self.state)
        for path, mode in ((fdb.home(), 0o700), (fdb.home() / 'outbox', 0o700), (Path(made[0]['draft']), 0o600), (Path(page), 0o600), (fdb.home() / 'state.json', 0o600)):
            self.assertEqual(path.stat().st_mode & 0o777, mode, str(path.name))

    def test_nothing_personal_or_secret_is_in_the_repository(self):
        """Runs on every push. It knows nobody's name: it looks for the shapes that leaks take."""
        root, names = self.repository_files()
        self.assertIn('fuck_data_brokers.py', names)
        local_only = [name for name in names if name.split('/')[0] in ('outbox', '.fuck_data_brokers') or name.endswith(('state.json', '.eml', 'send.html', 'forms.html', 'update.txt', 'message.txt'))]
        self.assertEqual(local_only, [], 'files that hold a real person\'s details are never committed')
        shapes = {
            'a path on someone\'s computer': r'[A-Za-z]:\\Users\\[^\\\s<]|/(?:home|Users)/(?!runner/)[a-z][a-z0-9_.-]+/|\bOneDrive\b|\bAppData\b',
            'a private network address': r'\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b',
            'a key or token': r'gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_-]{24,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----',
            'a saved password': r'(?i)\b(?:FDB_SMTP_PASS|password|passwd|secret|api[_-]?key)\b\s*[:=]\s*["\'][^"\'\s]{8,}["\']',
        }
        allowed_mail = re.compile(r'@(?:[a-z0-9-]+\.)*example(?:\.(?:com|org|net))?$|@users\.noreply\.github\.com$')
        known_mail = {'cai.communications@cai.gouv.qc.ca', 'someone@gmail.com', 'avery@gmail.com'}
        found = []
        for name in names:
            if name.endswith(('.png', '.jpg', '.ico', '.gif')):
                continue
            text = (root / name).read_text(encoding='utf-8', errors='replace')
            if name == 'test_fuck_data_brokers.py':  # this test holds the shapes themselves, and an obvious fake password
                text = text.split('    def test_nothing_personal_or_secret_is_in_the_repository')[0].replace('app-password-for-test', '')
            for what, shape in shapes.items():
                for hit in re.finditer(shape, text):
                    found.append(name + ': ' + what + ': ' + hit.group(0)[:40])
            if name in ('brokers.json', 'more_brokers.json', 'platforms.json'):
                continue  # the companies' own published privacy contacts
            for address in set(re.findall(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', text)):
                if not allowed_mail.search(address.lower()) and address.lower() not in known_mail:
                    found.append(name + ': an email address that is not a made-up one: ' + address)
            for phone in re.findall(r'\(\d{3}\)\s?\d{3}[-. ]\d{4}|\b\d{3}[-.]\d{3}[-.]\d{4}\b', text):
                found.append(name + ': a phone number: ' + phone)
        self.assertEqual(found, [])

    def test_the_leak_check_would_catch_a_leak(self):
        shapes = [r'[A-Za-z]:\\Users\\[^\\\s<]', r'/(?:home|Users)/(?!runner/)[a-z][a-z0-9_.-]+/', r'gh[pousr]_[A-Za-z0-9]{30,}', r'\(\d{3}\)\s?\d{3}[-. ]\d{4}']
        leaks = ['C:' + '\\' + 'Users' + '\\' + 'someone' + '\\' + 'file.txt', '/' + 'home' + '/someone/file', 'gh' + 'p_' + 'a' * 36, '(555) ' + '123-4567']
        for shape, leak in zip(shapes, leaks):
            self.assertRegex(leak, shape)

if __name__ == '__main__':
    unittest.main()
