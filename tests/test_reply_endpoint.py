import json
import os
import unittest
from unittest.mock import patch, MagicMock
from reply_transport import submit

class ReplyEndpointTests(unittest.TestCase):
    def test_send_endpoint_and_payload(self):
        chat="CLASSIC_2-test=="
        text="Pilot reply"
        with patch.dict(os.environ,{"MCP_REPLY_ENABLED":"true","MCP_AUTH_MODE":"oauth","UNIPILE_ACCOUNT_ID":"acc_test","UNIPILE_TEST_CHAT_ID":chat,"UNIPILE_API_KEY":"test-only"}), patch("reply_transport.build_opener") as opener:
            response=opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value=b'{"message_id":"out1"}'
            self.assertEqual(submit("acc_test",chat,text),"out1")
            request=opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url,"https://api.unipile.com/v2/acc_test/chats/CLASSIC_2-test%3D%3D/messages/send")
            self.assertEqual(request.get_method(),"POST")
            self.assertEqual(json.loads(request.data),{"text":text})
            self.assertEqual(opener.return_value.open.call_count,1)
