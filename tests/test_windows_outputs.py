"""MMDevice ownership, hot-plug races and property parsing, without a sound card."""

import ctypes as c
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from resonance import windows_outputs as win


class WindowsOutputsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(win, "os", SimpleNamespace(name="nt")))
        self.ole = self.enterContext(patch.object(win, "_ole", create=True))
        self.ole.CoInitializeEx.return_value = 0
        self.ole.CoCreateInstance.side_effect = self.create
        self.calls = self.enterContext(patch.object(win, "_call"))

    @staticmethod
    def create(*args):
        args[-1]._obj.value = 1
        return 0

    def test_empty_collection_differs_from_a_failed_query(self):
        def empty(obj, slot, *args):
            if obj.value == 1 and slot == 3:
                args[-1]._obj.value = 2

        self.calls.side_effect = empty
        self.assertEqual(win.endpoints(), [])
        self.assertEqual([args[0].value for args, _ in self.calls.call_args_list if args[1] == 2], [2, 1])
        self.ole.CoUninitialize.assert_called_once()
        self.ole.CoCreateInstance.side_effect = None
        self.ole.CoCreateInstance.return_value = -1
        with self.assertRaises(OSError):
            win.endpoints()
        self.assertEqual(self.ole.CoUninitialize.call_count, 2)

    def test_multimedia_unavailable_falls_back_to_console_and_frees_the_id(self):
        raw = c.create_unicode_buffer("endpoint-b")
        roles = []

        def call(obj, slot, *args):
            if slot == 4:
                roles.append(args[1])
                if args[1] == 1:
                    raise OSError(win._E_NOTFOUND, "no default")
                args[-1]._obj.value = 2
            if slot == 5:
                args[-1]._obj.value = c.addressof(raw)

        self.calls.side_effect = call
        self.assertEqual(win._default(c.c_void_p(1)), "endpoint-b")
        self.assertEqual(roles, [1, 0])
        self.ole.CoTaskMemFree.assert_called_once()

    def test_format_clamps_channels_and_clears_even_on_unplug(self):
        data = c.create_string_buffer(struct.pack("<HHI", 1, 8, 96000))

        def get_value(store, slot, key, prop):
            prop._obj.type = 65
            prop._obj.value.blob = win._Blob(8, c.addressof(data))

        self.calls.side_effect = get_value
        self.assertEqual(win._property(None, win._DEVICE_FORMAT), (2, 96000))
        self.calls.side_effect = OSError("disconnected")
        with self.assertRaises(OSError):
            win._property(None, win._DEVICE_FORMAT)
        self.assertEqual(self.ole.PropVariantClear.call_count, 2)

    def test_portaudio_pointer_and_existing_apartment_are_borrowed(self):
        self.ole.CoInitializeEx.return_value = win._RPC_E_CHANGED_MODE
        sd = SimpleNamespace(_libname="test.dll")

        def borrow(index, device):
            device._obj.value = 99
            return 0 if index == 7 else -1

        with patch.object(win, "_get_imm_device", return_value=borrow), patch.object(win, "_id", return_value="usb"):
            self.assertEqual(win.endpoint_id(sd, 7), "usb")
            with self.assertRaises(OSError):
                win.endpoint_id(sd, 8)
        self.calls.assert_not_called()
        self.ole.CoUninitialize.assert_not_called()
