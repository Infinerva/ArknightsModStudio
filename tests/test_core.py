"""Automated tests for ArknightsModPacker core logic and GUI initialization."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.exporter import ModSlotItem, export_mod_package
from app.gamedata import GameDataStore
from app.image_ops import (
    IllustTransform,
    NormCropRect,
    default_crop_for_aspect,
    render_illustration,
    smart_crop_for_subject,
)
from app.naming import ModTargetSpec, normalize_skin_key
from app.spine_ops import (
    SpineBundleSlot,
    load_spine_files_into_slots,
    merge_rgb_and_alpha,
    parse_atlas_pages,
    rewrite_atlas_pages,
)


class TestNaming(unittest.TestCase):
    def test_base_e1_paths(self) -> None:
        spec = ModTargetSpec("char_4245_alga", "奥尔佳", "base_e1")
        paths = spec.relative_paths()
        self.assertEqual(paths["illust"], "illustration/illust_char_4245_alga_1.png")
        self.assertEqual(paths["portrait"], "portrait/charportraits_char_4245_alga_1.png")
        self.assertEqual(paths["avatar"], "avatar/charavatars_char_4245_alga.png")
        self.assertEqual(spec.default_mod_name(), "奥尔佳_精一")

    def test_base_e2_paths(self) -> None:
        spec = ModTargetSpec("char_4245_alga", "奥尔佳", "base_e2")
        paths = spec.relative_paths()
        self.assertEqual(paths["illust"], "illustration/illust_char_4245_alga_2.png")
        self.assertEqual(paths["portrait"], "portrait/charportraits_char_4245_alga_2.png")
        self.assertEqual(paths["avatar"], "avatar/charavatars_elite_char_4245_alga_2.png")
        self.assertEqual(spec.default_mod_name(), "奥尔佳_精二")

    def test_skin_normalization_and_paths(self) -> None:
        self.assertEqual(
            normalize_skin_key("char_4207_branch", "yun#10"),
            "char_4207_branch_yun#10",
        )
        self.assertEqual(
            normalize_skin_key("char_4207_branch", "char_4207_branch@yun#10"),
            "char_4207_branch_yun#10",
        )
        self.assertEqual(
            normalize_skin_key("char_4039_horn", "illust_char_4039_horn_epoque#59.png"),
            "char_4039_horn_epoque#59",
        )

        spec = ModTargetSpec("char_4039_horn", "号角", "skin", skin_key="epoque#59", skin_name="锋光初现")
        paths = spec.relative_paths()
        self.assertEqual(paths["illust"], "illustration/illust_char_4039_horn_epoque#59.png")
        self.assertEqual(paths["portrait"], "portrait/charportraits_skins_char_4039_horn_epoque#59.png")
        self.assertEqual(paths["avatar"], "avatar/charavatars_skins_char_4039_horn_epoque#59.png")
        self.assertEqual(spec.default_mod_name(), "号角_锋光初现")


class TestImageAndExporter(unittest.TestCase):
    def test_smart_crop_for_subject(self) -> None:
        # 1000x1000 transparent canvas with a tall character placed off-center at x=[500..700], y=[100..900]
        img = Image.new("RGBA", (1000, 1000), (0, 0, 0, 0))
        for y in range(100, 900):
            for x in range(500, 700):
                img.putpixel((x, y), (180, 120, 90, 255))

        p_crop = smart_crop_for_subject(img, 0.5, mode="portrait")
        a_crop = smart_crop_for_subject(img, 1.0, mode="avatar")

        # Portrait must be 1:2 and centered around x=0.6
        p_cx = p_crop.x + p_crop.w / 2.0
        self.assertAlmostEqual(p_crop.w / p_crop.h, 0.5, places=2)
        self.assertAlmostEqual(p_cx, 0.6, delta=0.05)
        self.assertLess(p_crop.h, 0.6)

        # Avatar must be 1:1, tightly focused near top of subject (y~0.1..0.4)
        a_cx = a_crop.x + a_crop.w / 2.0
        self.assertAlmostEqual(a_crop.w / a_crop.h, 1.0, places=2)
        self.assertAlmostEqual(a_cx, 0.6, delta=0.05)
        self.assertLess(a_crop.y, 0.2)
        self.assertLess(a_crop.h, 0.35)

    def test_square_fit_render(self) -> None:
        src = Image.new("RGBA", (600, 1200), (200, 80, 120, 255))
        out = render_illustration(src, IllustTransform(square_fit=True, canvas_size=512, scale=1.0))
        self.assertEqual(out.size, (512, 512))
        # Left padding must remain transparent, center must be opaque
        self.assertEqual(out.getpixel((5, 256))[3], 0)
        self.assertEqual(out.getpixel((256, 256))[3], 255)

    def test_multi_slot_export_zip_and_folder(self) -> None:
        img1 = Image.new("RGB", (800, 1000), (100, 150, 200))
        img2 = Image.new("RGBA", (1000, 800), (220, 120, 60, 255))

        slot1 = ModSlotItem(
            spec=ModTargetSpec("char_4245_alga", "奥尔佳", "base_e1"),
            illust_image=img1,
            illust_transform=IllustTransform(square_fit=True, canvas_size=512),
            portrait_crop=default_crop_for_aspect(800, 1000, 0.5),
            avatar_crop=default_crop_for_aspect(800, 1000, 1.0),
        )
        slot2 = ModSlotItem(
            spec=ModTargetSpec("char_4245_alga", "奥尔佳", "base_e2"),
            illust_image=img2,
            illust_transform=IllustTransform(square_fit=False),
            portrait_crop=default_crop_for_aspect(1000, 800, 0.5),
            avatar_crop=default_crop_for_aspect(1000, 800, 1.0),
        )

        with tempfile.TemporaryDirectory() as td:
            res = export_mod_package(
                [slot1, slot2],
                mod_name="奥尔佳_原皮",
                output_dir=td,
                export_zip=True,
                export_folder=True,
            )
            self.assertIsNotNone(res.folder_path)
            self.assertIsNotNone(res.zip_path)
            self.assertTrue(res.folder_path.is_dir())
            self.assertTrue(res.zip_path.is_file())

            expected = {
                "modinfo.ini",
                "illustration/illust_char_4245_alga_1.png",
                "illustration/illust_char_4245_alga_2.png",
                "portrait/charportraits_char_4245_alga_1.png",
                "portrait/charportraits_char_4245_alga_2.png",
                "avatar/charavatars_char_4245_alga.png",
                "avatar/charavatars_elite_char_4245_alga_2.png",
            }
            with zipfile.ZipFile(res.zip_path, "r") as zf:
                self.assertEqual(set(zf.namelist()), expected)
                modinfo = zf.read("modinfo.ini").decode("utf-8")
                self.assertIn("type = modern", modinfo)
                self.assertIn("character = char_4245_alga", modinfo)

            # Verify output image dimensions
            with Image.open(res.folder_path / "illustration/illust_char_4245_alga_1.png") as im:
                self.assertEqual(im.size, (512, 512))
            with Image.open(res.folder_path / "illustration/illust_char_4245_alga_2.png") as im:
                self.assertEqual(im.size, (1000, 800))
            with Image.open(res.folder_path / "portrait/charportraits_char_4245_alga_1.png") as im:
                self.assertEqual(im.size, (180, 360))
            with Image.open(res.folder_path / "avatar/charavatars_elite_char_4245_alga_2.png") as im:
                self.assertEqual(im.size, (180, 180))

    def test_skin_table_parsing(self) -> None:
        store = GameDataStore()
        sample = {
            "charSkins": {
                "char_4207_branch#1": {"charId": "char_4207_branch", "illustId": "illust_char_4207_branch_1"},
                "char_4207_branch@yun#10": {
                    "charId": "char_4207_branch",
                    "illustId": "illust_char_4207_branch_yun#10",
                    "portraitId": "char_4207_branch_yun#10",
                    "displaySkin": {"skinName": "撷香霭", "skinGroupName": "0011/韵"},
                },
            }
        }
        count = store._parse_skin_table(sample)
        self.assertEqual(count, 1)
        skins = store.skins_by_char["char_4207_branch"]
        self.assertEqual(skins[0].skin_key, "char_4207_branch_yun#10")
        self.assertEqual(skins[0].skin_name, "撷香霭")


class TestSpineAndCombinedExport(unittest.TestCase):
    def test_atlas_parse_and_rewrite(self) -> None:
        atlas = (
            "\nchar_4152_morphs.png\n"
            "size: 672,672\n"
            "format: RGBA8888\n"
            "filter: Linear,Linear\n"
            "repeat: none\n"
            "head\n"
            "  rotate: false\n"
            "\nchar_4152_morphs2.png\n"
            "size: 512,512\n"
            "format: RGBA8888\n"
            "wing\n"
        )
        self.assertEqual(
            parse_atlas_pages(atlas),
            ["char_4152_morphs.png", "char_4152_morphs2.png"],
        )
        rewritten = rewrite_atlas_pages(
            atlas,
            ["dyn_illust_char_208_melan_epoque#1.png", "dyn_illust_char_208_melan_epoque#12.png"],
        )
        self.assertEqual(
            parse_atlas_pages(rewritten),
            ["dyn_illust_char_208_melan_epoque#1.png", "dyn_illust_char_208_melan_epoque#12.png"],
        )
        self.assertIn("  rotate: false", rewritten)

    def test_load_classify_alpha_merge_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Create front_ + build_ + split alpha test files
            (td_p / "front_char_old.skel").write_bytes(b"\x01\x02SKEL_FRONT")
            (td_p / "front_char_old.atlas").write_text(
                "\nchar_old.png\nsize: 64,64\nformat: RGBA8888\npart1\n",
                encoding="utf-8",
            )
            Image.new("RGB", (64, 64), (255, 100, 50)).save(td_p / "front_char_old.png")
            Image.new("L", (64, 64), 128).save(td_p / "front_char_old[alpha].png")

            (td_p / "build_char_old.skel").write_bytes(b"\x03\x04SKEL_BUILD")
            (td_p / "build_char_old.atlas").write_text(
                "\nbuild_char_old.png\nsize: 64,64\nformat: RGBA8888\npart2\n",
                encoding="utf-8",
            )
            Image.new("RGBA", (64, 64), (50, 200, 120, 255)).save(td_p / "build_char_old.png")

            slots = load_spine_files_into_slots([td_p], merge_split_alpha=True)
            self.assertIn("battle_front", slots)
            self.assertIn("build", slots)
            # Verify alpha merged into RGBA channel (128)
            front_img = slots["battle_front"].textures[0][1]
            self.assertEqual(front_img.getpixel((10, 10))[3], 128)

            # Export to a completely different operator's skin -> verify auto rename + atlas rewrite!
            spec = ModTargetSpec("char_208_melan", "玫兰莎", "skin", skin_key="epoque#1", skin_name="威塞克斯的信件")
            mod_slot = ModSlotItem(spec=spec, spine_slots=slots)
            out_dir = td_p / "out"
            res = export_mod_package([mod_slot], "玫兰莎_小人测试", out_dir, export_zip=True, export_folder=False)
            self.assertIsNotNone(res.zip_path)
            with zipfile.ZipFile(res.zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("spine/front_char_208_melan_epoque#1.skel", names)
                self.assertIn("spine/front_char_208_melan_epoque#1.atlas", names)
                self.assertIn("spine/front_char_208_melan_epoque#1.png", names)
                self.assertIn("spine/build_char_208_melan_epoque#1.skel", names)
                self.assertIn("spine/build_char_208_melan_epoque#1.atlas", names)
                self.assertIn("spine/build_char_208_melan_epoque#1.png", names)
                atlas_out = zf.read("spine/front_char_208_melan_epoque#1.atlas").decode("utf-8")
                self.assertIn("front_char_208_melan_epoque#1.png", atlas_out)


class TestHeadlessGUI(unittest.TestCase):
    def test_diffraction_foil_font_and_window(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from app.ui.diffraction_foil import (
            FOIL_PRESETS,
            UI_THEMES,
            activate_font,
            build_diffraction_spectrum,
            list_available_fonts,
            load_app_font,
            sample_diffraction_color,
            set_active_ui_palette,
            set_foil_style,
        )
        from app.ui.main_window import MainWindow
        from app.ui.settings_dialog import SettingsDialog
        from app.ui.theme import build_diffraction_qss

        lut = build_diffraction_spectrum(128, 1500.0, light_mode=False)
        self.assertEqual(len(lut), 128)
        for pkey in FOIL_PRESETS:
            set_foil_style(preset=pkey, custom_hex="#ff77cc", intensity_pct=110)
            c = sample_diffraction_color(0.35, light_mode=False)
            self.assertTrue(c.isValid())
        set_foil_style(preset="rainbow", intensity_pct=100)

        app = QApplication.instance() or QApplication([])
        fonts = list_available_fonts()
        font_keys = {f.key for f in fonts}
        for expected in (
            "余繁真素体",
            "猫啃什锦黑",
            "霞鹜臻楷",
            "明达明达无锋体",
            "阿里妈妈刀隶体",
            "也字工厂小石头",
            "system",
        ):
            self.assertIn(expected, font_keys)

        family = load_app_font(app)
        self.assertEqual(family, "LXGW ZhenKai")
        app.setStyleSheet(build_diffraction_qss(family, 14, "obsidian"))

        win = MainWindow()
        self.assertIsNotNone(win)
        self.assertIsNotNone(win.lamp)
        win.lamp.set_lamp_normalized(0.65, 0.25, lock=True)

        # Verify SettingsDialog live switch and safe cancel rollback
        orig_theme = win.settings.ui_theme
        orig_font = win.settings.font_key
        dlg = SettingsDialog(win.settings, win.apply_appearance_settings, lamp=win.lamp, parent=win)
        dlg._on_theme_selected("ivory")
        dlg._on_foil_preset_selected("sakura")
        self.assertEqual(win.settings.ui_theme, "ivory")
        dlg._on_cancel()
        self.assertEqual(win.settings.ui_theme, orig_theme)
        self.assertEqual(win.settings.font_key, orig_font)
        set_active_ui_palette("obsidian")
        activate_font("霞鹜臻楷", font_size_px=14, app=app)

        win.close()
        app.processEvents()

    def test_gallery_click_loads_image_and_auto_searches_operator(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from app.gamedata import CharacterInfo
        from app.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        # Seed store with representative operators including 1-char & prefix-overlapping names
        chars = [
            CharacterInfo("char_002_amiya", "阿米娅", "Amiya", 5, "caster"),
            CharacterInfo("char_113_cqbw", "W", "W", 6, "sniper"),
            CharacterInfo("char_003_kalts", "凯尔希", "Kal'tsit", 6, "medic"),
            CharacterInfo("char_1052_kalts2", "凯尔希·思衡托", "Kal'tsit Alt", 6, "medic"),
        ]
        win.store.characters = chars
        win.store._by_id = {c.char_id: c for c in chars}
        win._refresh_char_list()

        # Verify filename -> operator query inference
        q1, c1 = win.store.infer_operator_query_from_filename("阿米娅.png")
        self.assertEqual(q1, "阿米娅")
        self.assertIsNotNone(c1)
        self.assertEqual(c1.char_id, "char_002_amiya")

        q2, c2 = win.store.infer_operator_query_from_filename("W_精二.jpg")
        self.assertEqual(q2, "W")
        self.assertEqual(c2.char_id, "char_113_cqbw")

        q3, c3 = win.store.infer_operator_query_from_filename("winter_bg.png")
        self.assertIsNone(c3)
        self.assertEqual(q3, "winter_bg")

        q4, c4 = win.store.infer_operator_query_from_filename("凯尔希·思衡托_新皮.png")
        self.assertEqual(q4, "凯尔希·思衡托")
        self.assertEqual(c4.char_id, "char_1052_kalts2")

        q5, c5 = win.store.infer_operator_query_from_filename("illust_char_002_amiya_2.png")
        self.assertEqual(q5, "阿米娅")
        self.assertEqual(c5.char_id, "char_002_amiya")

        # Create a temp folder with sample illustration and simulate clicking it in the gallery
        with tempfile.TemporaryDirectory() as td:
            img_path = Path(td) / "阿米娅_精二.png"
            Image.new("RGBA", (320, 480), (90, 140, 220, 255)).save(img_path)

            win.illustGallery.dirInput.setText(td)
            win.illustGallery.refresh_folder()
            self.assertEqual(win.illustGallery.gridList.count(), 1)

            item = win.illustGallery.gridList.item(0)
            win.illustGallery._on_item_clicked(item)
            app.processEvents()

            self.assertIsNotNone(win._illust_img)
            self.assertEqual(win.searchInput.text(), "阿米娅")
            self.assertIsNotNone(win._current_char)
            self.assertEqual(win._current_char.char_id, "char_002_amiya")
            self.assertEqual(win.modNameInput.text(), "阿米娅_精二")

        win.close()
        app.processEvents()


class TestVoiceAndArchive(unittest.TestCase):
    def test_voice_filename_matching(self) -> None:
        from app.voice_archive_ops import match_voice_id_from_filename

        self.assertEqual(match_voice_id_from_filename("CN_001.wav"), "CN_001")
        self.assertEqual(match_voice_id_from_filename("任命助理.wav"), "CN_001")
        self.assertEqual(match_voice_id_from_filename("3星结束行动.wav"), "CN_030")
        self.assertEqual(match_voice_id_from_filename("非3星结束行动.wav"), "CN_031")
        self.assertEqual(match_voice_id_from_filename("克莱门莎_周年庆典.wav"), "CN_044")
        self.assertIsNone(match_voice_id_from_filename("random_bgm.wav"))

    def test_archive_voice_roundtrip_and_export_zip(self) -> None:
        from app.voice_archive_ops import (
            VoiceArchiveBundle,
            VoiceAudioClip,
            create_default_archive_template,
            create_default_voice_lines_template,
            import_voice_and_archive_from_paths,
            parse_m4a_text_dump,
            serialize_archive_dump,
            serialize_voice_text_dump,
        )

        arch = create_default_archive_template("阿米娅")
        arch[0].title_text = "自定义基础档案"
        arch[0].detail_text = "【代号】阿米娅\n自定义测试档案正文"
        arch_txt = serialize_archive_dump("char_002_amiya", arch)
        bucket, grp, parsed_arch, _ = parse_m4a_text_dump(arch_txt)
        self.assertEqual(bucket, "archive")
        self.assertEqual(grp, "char_002_amiya")
        self.assertEqual(len(parsed_arch), 9)
        self.assertEqual(parsed_arch[0].title_text, "自定义基础档案")
        self.assertIn("自定义测试档案正文", parsed_arch[0].detail_text)

        vlines = create_default_voice_lines_template("char_002_amiya")
        vlines[0].src = "博士，您工作辛苦了。"
        vlines[0].text = "博士，欢迎回来！"
        v_txt = serialize_voice_text_dump("char_002_amiya", vlines[:3])
        vb, vgrp, _, parsed_v = parse_m4a_text_dump(v_txt)
        self.assertEqual(vb, "voice")
        self.assertEqual(vgrp, "char_002_amiya")
        self.assertEqual(len(parsed_v), 3)
        self.assertEqual(parsed_v[0].voice_id, "CN_001")
        self.assertEqual(parsed_v[0].text, "博士，欢迎回来！")

        bundle = VoiceArchiveBundle(
            archive_enabled=True,
            archive_entries=parsed_arch,
            voice_text_enabled=True,
            voice_lines=parsed_v,
            voice_audio_enabled=True,
            voice_group="Voice_CN",
            voice_clips={
                "CN_001": VoiceAudioClip("CN_001", "任命助理.wav", wav_bytes=b"RIFF\x00\x00\x00\x00WAVE"),
                "CN_030": VoiceAudioClip("CN_030", "3星结束行动.wav", wav_bytes=b"RIFF\x00\x00\x00\x00WAVE"),
            },
        )
        spec = ModTargetSpec("char_002_amiya", "阿米娅", "base_e2")
        slot = ModSlotItem(spec=spec, voice_archive=bundle)

        with tempfile.TemporaryDirectory() as td:
            res = export_mod_package([slot], "阿米娅_语音档案", td, export_zip=True, export_folder=False)
            self.assertIsNotNone(res.zip_path)
            with zipfile.ZipFile(res.zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("modinfo.ini", names)
                self.assertIn("archive/mod.ini", names)
                self.assertIn("archive/text/archive/char_002_amiya.txt", names)
                self.assertIn("voice_text/mod.ini", names)
                self.assertIn("voice_text/text/voice/char_002_amiya.txt", names)
                self.assertIn("voice_audio/mod.ini", names)
                self.assertIn("voice_audio/wav/CN_001.wav", names)
                self.assertIn("voice_audio/wav/CN_030.wav", names)
                audio_ini = zf.read("voice_audio/mod.ini").decode("utf-8")
                self.assertIn("character = char_002_amiya", audio_ini)
                self.assertIn("auto_map_by_stem = true", audio_ini)
                self.assertNotIn("CN_001 =", audio_ini)
                self.assertNotIn("CN_030 =", audio_ini)

            # Also verify importing the exported ZIP back into VoiceArchiveBundle
            reimported, _notes = import_voice_and_archive_from_paths([str(res.zip_path)])
            self.assertEqual(len(reimported.archive_entries), 9)
            self.assertEqual(len(reimported.voice_lines), 3)
            self.assertIn("CN_001", reimported.voice_clips)
            self.assertIn("CN_030", reimported.voice_clips)


class TestModManager(unittest.TestCase):
    def test_categories_toggle_move_import_and_config_sync(self) -> None:
        from app.mod_manager import (
            create_category,
            delete_category_if_empty,
            import_mod_into_library,
            move_mod_to_category,
            rename_category,
            scan_mod_library,
            set_mod_enabled,
            sync_m4a_config_paths,
        )

        with tempfile.TemporaryDirectory() as td:
            lib = Path(td) / "mods"
            lib.mkdir()
            # Reserved M4A dirs must be ignored
            (lib / "logs").mkdir()
            (lib / "dump").mkdir()

            # Create categories & import a sample ZIP mod
            create_category(lib, "立绘收藏")
            create_category(lib, "语音套装")

            sample_zip = Path(td) / "阿米娅_精二.zip"
            with zipfile.ZipFile(sample_zip, "w") as zf:
                zf.writestr("modinfo.ini", "[mod]\ntype = modern\n")
                zf.writestr("illustration/illust_char_002_amiya_2.png", b"\x89PNG\r\n\x1a\n")

            installed = import_mod_into_library(sample_zip, lib, category="立绘收藏", enabled=True)
            self.assertTrue(installed.is_dir())

            cats, mods = scan_mod_library(lib)
            self.assertIn("立绘收藏", cats)
            self.assertIn("语音套装", cats)
            self.assertNotIn("logs", cats)
            self.assertEqual(len(mods), 1)
            self.assertEqual(mods[0].name, "阿米娅_精二")
            self.assertTrue(mods[0].enabled)
            self.assertIn("立绘", mods[0].tags)

            # Native DISABLE_ toggle
            disabled_p = set_mod_enabled(mods[0].path, False)
            self.assertTrue(disabled_p.name.startswith("DISABLE_"))
            _, mods2 = scan_mod_library(lib)
            self.assertFalse(mods2[0].enabled)

            enabled_p = set_mod_enabled(disabled_p, True)
            self.assertFalse(enabled_p.name.startswith("DISABLE_"))

            # Move mod to another category & rename category & delete empty category
            moved = move_mod_to_category(lib, enabled_p, "语音套装")
            self.assertEqual(moved.parent.name, "语音套装")
            delete_category_if_empty(lib, "立绘收藏")
            rename_category(lib, "语音套装", "常用合集")
            cats3, mods3 = scan_mod_library(lib)
            self.assertEqual(cats3, ["常用合集"])
            self.assertEqual(mods3[0].category, "常用合集")

            # Safe M4A config.ini sync preserves comments and creates .bak
            m4a_dir = Path(td) / "M4A"
            m4a_dir.mkdir()
            cfg = m4a_dir / "config.ini"
            cfg.write_text("# comment\nmod_base_dir = C:\\old\\mods\nhotkey_reload = F10\n", encoding="utf-8")
            ok, _msg = sync_m4a_config_paths(m4a_dir, lib)
            self.assertTrue(ok)
            self.assertTrue((m4a_dir / "config.ini.akpacker.bak").is_file())
            updated = cfg.read_text(encoding="utf-8")
            self.assertIn(f"mod_base_dir = {lib.resolve()}", updated)
            self.assertIn("hotkey_reload = F10", updated)

    def test_panic_hide_restore_and_smart_zip_category(self) -> None:
        from app.mod_manager import (
            create_category,
            detect_zip_smart_category,
            discover_zip_mods_in_dir,
            import_mod_into_library,
            is_panic_mode_active,
            panic_hide_all_mods,
            panic_restore_mods,
            scan_mod_library,
            set_mod_enabled,
            update_m4a_reload_hotkey,
        )

        with tempfile.TemporaryDirectory() as td:
            lib = Path(td) / "lib"
            zips_dir = Path(td) / "zips"
            zips_dir.mkdir()

            z_ill = zips_dir / "amiya_illust.zip"
            with zipfile.ZipFile(z_ill, "w") as zf:
                zf.writestr("illustration/illust_char_002_amiya_2.png", b"\x89PNG")
            z_all = zips_dir / "clemnt_full.zip"
            with zipfile.ZipFile(z_all, "w") as zf:
                zf.writestr("illustration/illust_char_4231_clemnt_2.png", b"\x89PNG")
                zf.writestr("voice/wav/CN_001.wav", b"RIFF")

            self.assertEqual(detect_zip_smart_category(z_ill), "静态立绘")
            self.assertEqual(detect_zip_smart_category(z_all), "全套合集")
            self.assertEqual(len(discover_zip_mods_in_dir(zips_dir)), 2)

            p1 = import_mod_into_library(z_ill, lib, category="立绘", enabled=True)
            p2 = import_mod_into_library(z_all, lib, category="合集", enabled=False)
            self.assertTrue(p1.is_dir())
            self.assertTrue(p2.name.startswith("DISABLE_"))

            # Panic hide -> only p1 gets hidden; p2 stays disabled
            cnt, errs = panic_hide_all_mods(lib)
            self.assertEqual(cnt, 1)
            self.assertEqual(errs, [])
            self.assertTrue(is_panic_mode_active(lib))
            _, mods_hidden = scan_mod_library(lib)
            self.assertTrue(all(not m.enabled for m in mods_hidden))

            # Panic restore -> ONLY p1 returns to enabled; p2 remains disabled!
            rcnt, rerrs = panic_restore_mods(lib)
            self.assertEqual(rcnt, 1)
            self.assertEqual(rerrs, [])
            self.assertFalse(is_panic_mode_active(lib))
            _, mods_after = scan_mod_library(lib)
            by_name = {m.name: m.enabled for m in mods_after}
            self.assertTrue(by_name["amiya_illust"])
            self.assertFalse(by_name["clemnt_full"])

            # Hotkey config update
            m4a = Path(td) / "M4A"
            m4a.mkdir()
            (m4a / "config.ini").write_text("hotkey_reload = F10\n", encoding="utf-8")
            ok, _ = update_m4a_reload_hotkey(m4a, "F12")
            self.assertTrue(ok)
            self.assertIn("hotkey_reload = F12", (m4a / "config.ini").read_text(encoding="utf-8"))

    def test_conflict_detection_and_panic_cooldown(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from app.config import AppSettings
        from app.mod_manager import scan_mod_library, set_mod_enabled
        from app.ui.mod_manager_panel import ModManagerPanelWidget

        with tempfile.TemporaryDirectory() as td:
            lib = Path(td) / "mods"
            lib.mkdir()

            # 1) Cross-mod collision with #2 vs _2 normalization (a_mod loads before b_mod)
            a_mod = lib / "a_mod" / "illustration"
            a_mod.mkdir(parents=True)
            (a_mod / "illust_char_420_flamtl#2.png").write_bytes(b"\x89PNG")

            b_mod = lib / "b_mod" / "illustration"
            b_mod.mkdir(parents=True)
            (b_mod / "illust_char_420_flamtl_2.png").write_bytes(b"\x89PNG")

            # 2) Internal subfolder diff collision (pc_shu root + pc_shu/差分)
            shu = lib / "pc_shu"
            (shu / "差分").mkdir(parents=True)
            (shu / "illust_char_2025_shu_1.png").write_bytes(b"\x89PNG")
            (shu / "差分" / "illust_char_2025_shu#1.png").write_bytes(b"\x89PNG")

            # 3) Two voice mods for DIFFERENT characters -> must NOT falsely conflict!
            v1 = lib / "voice_amiya"
            (v1 / "wav").mkdir(parents=True)
            (v1 / "mod.ini").write_text("[mod]\ntype = audio\ncharacter = char_002_amiya\n", encoding="utf-8")
            (v1 / "wav" / "任命助理.wav").write_bytes(b"RIFF")

            v2 = lib / "voice_kalts"
            (v2 / "wav").mkdir(parents=True)
            (v2 / "mod.ini").write_text("[mod]\ntype = audio\ncharacter = char_003_kalts\n", encoding="utf-8")
            (v2 / "wav" / "任命助理.wav").write_bytes(b"RIFF")

            _cats, mods = scan_mod_library(lib)
            by_name = {m.name: m for m in mods}

            self.assertIsNotNone(by_name["a_mod"].conflict)
            self.assertFalse(by_name["a_mod"].conflict.is_overridden)  # a_mod wins
            self.assertIsNotNone(by_name["b_mod"].conflict)
            self.assertTrue(by_name["b_mod"].conflict.is_overridden)  # b_mod overridden

            self.assertIsNotNone(by_name["pc_shu"].conflict)
            self.assertIn("illust_char_2025_shu_1", by_name["pc_shu"].conflict.internal_keys)

            # Different characters' voice mods must have zero conflict
            self.assertIsNone(by_name["voice_amiya"].conflict)
            self.assertIsNone(by_name["voice_kalts"].conflict)

            # Disabling b_mod resolves a_mod's conflict cleanly
            set_mod_enabled(by_name["b_mod"].path, False)
            _cats2, mods2 = scan_mod_library(lib)
            by_name2 = {m.name: m for m in mods2}
            self.assertIsNone(by_name2["a_mod"].conflict)
            self.assertIsNone(by_name2["b_mod"].conflict)

            # 4) Verify Privacy Shield (custom hotkey parsing + mouse middle/side buttons + cover + toggle)
            from PyQt5.QtCore import Qt
            from app.hotkey import (
                MOD_ALT,
                MOD_CONTROL,
                MOD_SHIFT,
                VK_MBUTTON,
                VK_XBUTTON1,
                parse_hotkey_string,
                qt_key_event_to_hotkey_string,
                qt_mouse_event_to_hotkey_string,
            )

            self.assertEqual(parse_hotkey_string("F11"), (0x7A, 0, "F11"))
            self.assertEqual(parse_hotkey_string("鼠标中键"), (VK_MBUTTON, 0, "鼠标中键"))
            self.assertEqual(parse_hotkey_string("Alt+鼠标中键"), (VK_MBUTTON, MOD_ALT, "Alt+鼠标中键"))
            self.assertEqual(parse_hotkey_string("鼠标侧键1"), (VK_XBUTTON1, 0, "鼠标侧键1"))
            self.assertEqual(parse_hotkey_string("Alt+Z"), (ord("Z"), MOD_ALT, "Alt+Z"))
            self.assertEqual(
                parse_hotkey_string("Ctrl+Shift+H"),
                (ord("H"), MOD_CONTROL | MOD_SHIFT, "Ctrl+Shift+H"),
            )
            self.assertEqual(parse_hotkey_string("`"), (0xC0, 0, "`"))
            self.assertEqual(
                qt_key_event_to_hotkey_string(Qt.Key_Q, int(Qt.AltModifier)),
                "Alt+Q",
            )
            self.assertEqual(
                qt_mouse_event_to_hotkey_string(int(Qt.MiddleButton), 0),
                "鼠标中键",
            )
            self.assertEqual(
                qt_mouse_event_to_hotkey_string(int(Qt.MiddleButton), int(Qt.AltModifier)),
                "Alt+鼠标中键",
            )

            cover_png = Path(td) / "cover_demo.png"
            Image.new("RGBA", (320, 180), (40, 80, 120, 255)).save(cover_png)

            app = QApplication.instance() or QApplication([])
            cfg = AppSettings(
                mod_library_dir=str(lib),
                m4a_dir=str(Path(td) / "no_m4a"),
                panic_hotkey="Alt+Z",
                privacy_cover_image=str(cover_png),
                privacy_mute_game=True,
                privacy_cover_game=True,
            )
            panel = ModManagerPanelWidget(cfg)
            self.assertFalse(panel.conflictBadgeBtn.isHidden())  # pc_shu still has internal conflict
            self.assertIn("冲突", panel.conflictBadgeBtn.text())
            self.assertIn("cover_demo.png", panel.btnPickCover.text())

            # Toggle shield ON -> active, overlay loaded with custom image, zero mod folders renamed!
            active = panel.toggle_privacy_shield()
            self.assertTrue(active)
            self.assertTrue(panel._shield.is_active)
            self.assertIsNotNone(panel._shield._overlay._pixmap)
            # Confirm mod folders were NOT touched at all
            self.assertTrue((lib / "a_mod").is_dir())

            # Toggle shield OFF via shutdown -> cleanly deactivated
            panel.shutdown_privacy_shield()
            self.assertFalse(panel._shield.is_active)
            panel.close()
            app.processEvents()

    def test_conflict_resolver_pack_expansion_and_internal_swap(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from app.mod_manager import (
            build_conflict_groups,
            resolve_internal_diff_conflict,
            scan_mod_library,
        )
        from app.ui.conflict_resolver_dialog import ConflictResolverDialog

        with tempfile.TemporaryDirectory() as td:
            lib = Path(td) / "mods"
            lib.mkdir()

            # 1) Multi-mod pack with a stray root 'Mod列表.txt' MUST expand into a Category of sub-mods
            pack = lib / "六星合集"
            (pack / "烛煌_夜行烛火" / "illustration").mkdir(parents=True)
            (pack / "Mod列表.txt").write_text("list", encoding="utf-8")
            Image.new("RGBA", (64, 64), (200, 40, 40, 255)).save(
                pack / "烛煌_夜行烛火" / "illustration" / "illust_char_1040_blaze2_nlc#1.png"
            )
            (pack / "其他干员" / "illustration").mkdir(parents=True)
            Image.new("RGBA", (64, 64), (40, 200, 40, 255)).save(
                pack / "其他干员" / "illustration" / "illust_char_002_amiya_2.png"
            )

            # Standalone mod colliding ONLY with 烛煌_夜行烛火
            solo = lib / "烛煌" / "illustration"
            solo.mkdir(parents=True)
            Image.new("RGBA", (64, 64), (40, 80, 220, 255)).save(
                solo / "illust_char_1040_blaze2_nlc#1.png"
            )

            # 2) Internal diff conflict (pc_shu root vs pc_shu/差分) with distinct pixel colors
            shu = lib / "pc_shu"
            (shu / "差分").mkdir(parents=True)
            Image.new("RGBA", (32, 32), (10, 20, 30, 255)).save(shu / "illust_char_2025_shu_1.png")
            Image.new("RGBA", (32, 32), (240, 230, 220, 255)).save(shu / "差分" / "illust_char_2025_shu_1.png")

            cats, mods = scan_mod_library(lib)
            self.assertIn("六星合集", cats)
            groups = build_conflict_groups(mods, lib)
            self.assertEqual(len(groups), 2)

            # Open ConflictResolverDialog headlessly and resolve peer conflict by keeping standalone 烛煌
            app = QApplication.instance() or QApplication([])
            dlg = ConflictResolverDialog(str(lib), theme_key="ivory")
            self.assertEqual(len(dlg._all_groups), 2)
            peer_g = next(g for g in dlg._all_groups if g.kind == "peer")
            self.assertIsNotNone(peer_g.winner_preview)
            self.assertIsNotNone(peer_g.loser_preview)

            # Keep standalone 烛煌 -> ONLY 烛煌_夜行烛火 inside 六星合集 gets DISABLE_, 其他干员 stays active!
            dlg._resolve_peer(keep=peer_g.loser, disable=peer_g.winner)
            self.assertTrue((pack / "DISABLE_烛煌_夜行烛火").is_dir())
            self.assertTrue((pack / "其他干员").is_dir())

            # Resolve internal diff by switching to diff version -> pixels swap cleanly & backup kept in DISABLE_差分!
            int_g = next(g for g in dlg._all_groups if g.kind == "internal")
            resolve_internal_diff_conflict(int_g, use_diff=True)
            self.assertTrue((shu / "DISABLE_差分").is_dir())
            with Image.open(shu / "illust_char_2025_shu_1.png") as active_im:
                self.assertEqual(active_im.getpixel((0, 0)), (240, 230, 220, 255))
            with Image.open(shu / "DISABLE_差分" / "illust_char_2025_shu_1.png") as bak_im:
                self.assertEqual(bak_im.getpixel((0, 0)), (10, 20, 30, 255))

            dlg.reload_conflicts()
            self.assertEqual(len(dlg._all_groups), 0)
            dlg.close()
            app.processEvents()

    def test_illust_extract_helpers_and_ui(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from app.ab_extractor import (
            _is_lowres_b_illust_key,
            _label_for_illust_key,
            _merge_illust_rgb_and_alpha,
        )
        from app.ui.main_window import MainWindow

        self.assertTrue(_is_lowres_b_illust_key("char_002_amiya_2b"))
        self.assertTrue(_is_lowres_b_illust_key("char_002_amiya_winter#1b"))
        self.assertFalse(_is_lowres_b_illust_key("char_002_amiya_2"))
        self.assertFalse(_is_lowres_b_illust_key("char_002_amiya_1+"))
        self.assertFalse(_is_lowres_b_illust_key("char_002_amiya_winter#1"))

        self.assertEqual(_label_for_illust_key("char_002_amiya_1", "char_002_amiya"), "精一")
        self.assertEqual(_label_for_illust_key("char_002_amiya_2", "char_002_amiya"), "精二")
        self.assertEqual(
            _label_for_illust_key(
                "char_002_amiya_winter#1",
                "char_002_amiya",
                {"char_002_amiya_winter#1": "报童"},
            ),
            "报童",
        )

        # Verify split RGB (2048-like) + half-res grayscale Alpha merge
        rgb = Image.new("RGB", (128, 128), (200, 100, 50))
        alpha_gray = Image.new("RGB", (64, 64), (140, 140, 140))
        merged = _merge_illust_rgb_and_alpha(rgb, alpha_gray)
        self.assertEqual(merged.size, (128, 128))
        self.assertEqual(merged.getpixel((64, 64)), (200, 100, 50, 140))

        # Verify Alpha8 texture (RGB=0, A=90) also merges cleanly
        alpha8 = Image.new("RGBA", (64, 64), (0, 0, 0, 90))
        merged8 = _merge_illust_rgb_and_alpha(rgb, alpha8)
        self.assertEqual(merged8.getpixel((64, 64)), (200, 100, 50, 90))

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        self.assertTrue(hasattr(win, "btnTopExtractIllust"))
        self.assertTrue(hasattr(win, "btnExtractAllIllust"))
        self.assertTrue(hasattr(win, "btnExtractIllustAb"))
        self.assertTrue(hasattr(win, "btnOpenIllustExtractDir"))
        win.close()
        app.processEvents()


class TestHomeUiOperatorKitAndAssetHub(unittest.TestCase):
    def test_home_ui_meta_split_and_export(self) -> None:
        from app.home_ui_ops import (
            export_home_ui_mod,
            load_home_meta_table,
            split_wide_image_to_home_bg_pair,
        )
        from app.mod_manager import scan_mod_library

        meta = load_home_meta_table()
        self.assertGreaterEqual(len(meta["backgrounds"]), 30)
        self.assertGreaterEqual(len(meta["themes"]), 15)
        self.assertGreaterEqual(len(meta["namecards"]), 30)
        self.assertIn("bg_anniversary_1", meta["backgrounds"])

        wide = Image.new("RGBA", (1920, 1080), (40, 120, 220, 255))
        left_im, right_im = split_wide_image_to_home_bg_pair(wide, half_width=910, height=1024)
        self.assertEqual(left_im.size, (910, 1024))
        self.assertEqual(right_im.size, (910, 1024))

        with tempfile.TemporaryDirectory() as td:
            res = export_home_ui_mod(
                replacements={
                    "bg_anniversary_1_left.png": left_im,
                    "bg_anniversary_1_right.png": right_im,
                    "namecardstyle_nc_rhodes_default_largebg.png": Image.new("RGBA", (128, 72), (255, 0, 0, 255)),
                },
                mod_name="测试主界面",
                output_dir=td,
                export_zip=True,
                export_folder=True,
            )
            self.assertIsNotNone(res.zip_path)
            self.assertIsNotNone(res.folder_path)
            with zipfile.ZipFile(res.zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("modinfo.ini", names)
                self.assertIn("bg_anniversary_1_left.png", names)
                self.assertIn("bg_anniversary_1_right.png", names)
                self.assertIn("namecardstyle_nc_rhodes_default_largebg.png", names)

            # Verify Mod Manager tags it as 主界面/UI
            _cats, mods = scan_mod_library(Path(td))
            self.assertEqual(len(mods), 1)
            self.assertIn("主界面/UI", mods[0].tags)

    def test_operator_kit_store_renderer_and_direct_match_export(self) -> None:
        from app.mod_manager import scan_mod_library
        from app.operator_kit_ops import (
            DirectMatchRule,
            OperatorKitStore,
            export_operator_kit_mod,
            render_skill_description,
            serialize_direct_match_txt,
        )

        store = OperatorKitStore()
        self.assertGreaterEqual(store.count, 400)
        amiya = store.get("char_002_amiya")
        self.assertIsNotNone(amiya)
        self.assertIsNotNone(amiya.token)
        self.assertGreaterEqual(len(amiya.skills), 3)
        self.assertGreaterEqual(len(amiya.modules), 1)

        tpl = "最大生命值<@ba.vdown>-{-max_hp:0%}</>；攻击力<@ba.vup>+{atk:0%}</>，攻速<@ba.vup>+{attack_speed}</>"
        bb = {"max_hp": -0.75, "atk": 0.6, "attack_speed": 60.0}
        plain = render_skill_description(tpl, bb, rich_text=False)
        rich = render_skill_description(tpl, bb, rich_text=True)
        self.assertEqual(plain, "最大生命值-75%；攻击力+60%，攻速+60")
        self.assertIn("<color=#FF6237>-75%</color>", rich)
        self.assertIn("<color=#0098DC>+60%</color>", rich)

        # Verify bracketed blackboard keys (e.g. Nian S3) & {duration} fallback leave 0 unresolved placeholders
        nian = store.get("char_2014_nian")
        self.assertIsNotNone(nian)
        nian_s3_m3 = nian.skills[2].levels[-1]
        nian_plain = render_skill_description(
            nian_s3_m3.description, nian_s3_m3.blackboard, duration=nian_s3_m3.duration
        )
        self.assertNotIn("{", nian_plain)
        self.assertIn("+120%", nian_plain)
        self.assertIn("+80%", nian_plain)

        zebra = store.get("char_304_zebra")
        self.assertIsNotNone(zebra)
        z_lv = zebra.skills[1].levels[-1]
        z_plain = render_skill_description(z_lv.description, z_lv.blackboard, duration=z_lv.duration)
        self.assertNotIn("{", z_plain)

        rules = [
            DirectMatchRule("token", "信物", amiya.token.name, "兔兔的信物", "strict"),
            DirectMatchRule("skill_desc", "技能", plain, "自定义技能文案", "strict"),
            # Duplicate should be deduplicated
            DirectMatchRule("skill_desc", "技能重复", plain, "自定义技能文案", "strict"),
        ]
        txt = serialize_direct_match_txt(rules, comment_header="target = char_002_amiya")
        self.assertEqual(txt.count("[entry]"), 2)
        self.assertIn("match_mode = strict", txt)
        self.assertIn("兔兔的信物", txt)

        with tempfile.TemporaryDirectory() as td:
            res = export_operator_kit_mod(
                char_id="char_002_amiya",
                mod_name="阿米娅_角色文案",
                output_dir=td,
                text_rules=rules,
                export_zip=True,
                export_folder=True,
            )
            self.assertIsNotNone(res.zip_path)
            with zipfile.ZipFile(res.zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("modinfo.ini", names)
                self.assertIn("kit_text/mod.ini", names)
                self.assertIn("kit_text/text/char_002_amiya_kit.txt", names)
                ini = zf.read("kit_text/mod.ini").decode("utf-8")
                self.assertIn("text_type = direct_match", ini)

            _cats, mods = scan_mod_library(Path(td))
            self.assertEqual(len(mods), 1)
            self.assertIn("显示文本", mods[0].tags)

    def test_asset_hub_metadata_and_mainwindow_7_workspaces(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        from app.asset_hub import ASSET_CATEGORIES, _logical_stem
        from app.ui.main_window import MainWindow

        self.assertGreaterEqual(len(ASSET_CATEGORIES), 10)
        for cat in ASSET_CATEGORIES:
            self.assertTrue(cat.title and cat.description and cat.where_in_game and cat.search_subdirs)
        self.assertEqual(_logical_stem("[uc]tm_arcade_1.1a2b3c.ab"), "tm_arcade_1")
        self.assertEqual(_logical_stem("skill_icons_0.c46575.ab"), "skill_icons_0")

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        self.assertEqual(win.workspaceStack.count(), 8)
        self.assertEqual(win.topActionsStack.count(), 8)
        self.assertEqual(len(win._studio_actions), 6)

        # Verify switching across all 8 pages updates button text, sidebar, and footer cleanly
        win._switch_workspace(3)  # Home UI Studio
        self.assertIn("主界面工坊", win.btnStudioMenu.text())
        self.assertFalse(win.operatorSidebar.isVisibleTo(win))
        self.assertTrue(win.footerBar.isVisibleTo(win))

        win._switch_workspace(4)  # Operator Kit Studio
        self.assertIn("角色工坊", win.btnStudioMenu.text())
        self.assertTrue(win.operatorSidebar.isVisibleTo(win))
        self.assertTrue(win.footerBar.isVisibleTo(win))

        win._switch_workspace(5)  # Dynamic Illustration Studio
        self.assertIn("动态立绘工坊", win.btnStudioMenu.text())
        self.assertTrue(win.operatorSidebar.isVisibleTo(win))
        self.assertTrue(win.footerBar.isVisibleTo(win))

        win._switch_workspace(6)  # Asset Unpack Hub
        self.assertTrue(win.btnModeAssetHub.isChecked())
        self.assertFalse(win.operatorSidebar.isVisibleTo(win))
        self.assertFalse(win.footerBar.isVisibleTo(win))

        win._switch_workspace(7)  # Mod Manager
        self.assertTrue(win.btnModeMods.isChecked())
        self.assertFalse(win.operatorSidebar.isVisibleTo(win))
        self.assertFalse(win.footerBar.isVisibleTo(win))

        win.close()
        app.processEvents()

    def test_dyn_illust_part_repack_version_tweak_and_export(self) -> None:
        import json
        from app.dyn_illust_ops import (
            DynIllustProject,
            apply_json_skeleton_tweaks,
            detect_spine_version,
            export_all_regions_to_dir,
            export_dyn_illust_mod,
            extract_region_upright,
            import_dyn_illust_from_paths,
            inspect_json_skeleton,
            repack_region_into_page,
            repack_regions_from_dir,
        )
        from app.mod_manager import scan_mod_library
        from app.spine_ops import SpineBundleSlot
        from app.spine_renderer import AtlasRegion, assemble_spine_setup_pose

        # 1. Upright extract & lossless repack of a rotate=90 region (zero bleed to neighbors!)
        page = Image.new("RGBA", (128, 128), (10, 20, 30, 255))
        reg = AtlasRegion(
            name="hair_front",
            page_index=0,
            x=10,
            y=20,
            width=30,
            height=20,
            orig_w=30,
            orig_h=20,
            offset_x=0,
            offset_y=0,
            rotate=90,
        )
        upright = extract_region_upright(page, reg)
        self.assertEqual(upright.size, (30, 20))
        edited = Image.new("RGBA", (30, 20), (240, 80, 160, 255))
        repacked = repack_region_into_page(page, reg, edited)
        self.assertEqual(repacked.getpixel((15, 25)), (240, 80, 160, 255))
        self.assertEqual(repacked.getpixel((5, 5)), (10, 20, 30, 255))
        self.assertEqual(repacked.getpixel((35, 25)), (10, 20, 30, 255))

        # 2. Spine 3.8.99 JSON version check + setup-pose render + JSON root/slot tweaks
        sample_atlas = (
            "\ndyn_illust_char_002_amiya.png\n"
            "size: 256,256\nformat: RGBA8888\nfilter: Linear,Linear\nrepeat: none\n"
            "bg_part\n  rotate: false\n  xy: 4, 4\n  size: 100, 100\n  orig: 100, 100\n  offset: 0, 0\n  index: -1\n"
            "hero_part\n  rotate: false\n  xy: 110, 4\n  size: 100, 100\n  orig: 100, 100\n  offset: 0, 0\n  index: -1\n"
        )
        sample_json = {
            "skeleton": {"hash": "test", "spine": "3.8.99", "width": 200, "height": 200},
            "bones": [{"name": "root"}],
            "slots": [
                {"name": "layer_1", "bone": "root", "attachment": "bg_part"},
                {"name": "layer_2", "bone": "root", "attachment": "hero_part"},
            ],
            "skins": [
                {
                    "name": "default",
                    "attachments": {
                        "layer_1": {"bg_part": {"width": 100, "height": 100}},
                        "layer_2": {"hero_part": {"width": 100, "height": 100}},
                    },
                }
            ],
            "animations": {"Idle": {}},
        }
        slot = SpineBundleSlot(
            kind="dyn_illust",
            enabled=True,
            skel_bytes=json.dumps(sample_json).encode("utf-8"),
            skel_ext=".json",
            skel_source_name="dyn_illust_char_002_amiya.json",
            atlas_text=sample_atlas,
            atlas_source_name="dyn_illust_char_002_amiya.atlas",
            textures=[("dyn_illust_char_002_amiya.png", Image.new("RGBA", (256, 256), (40, 60, 120, 255)))],
        )
        ver, ok38, _msg = detect_spine_version(slot.skel_bytes, slot.skel_ext)
        self.assertTrue(ok38)
        self.assertTrue(ver.startswith("3.8"))

        assembled = assemble_spine_setup_pose(slot.skel_bytes, slot.skel_ext, slot.atlas_text)
        self.assertEqual(len(assembled.parts), 2)

        summary = inspect_json_skeleton(slot.skel_bytes)
        self.assertIsNotNone(summary)
        self.assertIn("Idle", summary.animations)
        tweaked = apply_json_skeleton_tweaks(
            slot.skel_bytes, scale_mul=1.25, offset_x=30.0, offset_y=-15.0, hidden_slots={"layer_1"}
        )
        t_summary = inspect_json_skeleton(tweaked)
        self.assertAlmostEqual(t_summary.root_scale, 1.25, places=3)
        self.assertAlmostEqual(t_summary.root_x, 30.0, places=2)
        self.assertEqual(dict(t_summary.slots)["layer_1"], "")
        self.assertNotEqual(dict(t_summary.slots)["layer_2"], "")

        # 3. Batch export all parts + batch repack + full export ZIP/folder + reimport + ModManager tag
        with tempfile.TemporaryDirectory() as td:
            parts_dir = Path(td) / "parts"
            saved_parts = export_all_regions_to_dir(slot.atlas_text, [slot.textures[0][1]], parts_dir)
            self.assertEqual(len(saved_parts), 2)
            Image.new("RGBA", (100, 100), (0, 255, 128, 255)).save(saved_parts[0], format="PNG")
            new_pages, repacked_cnt = repack_regions_from_dir(slot.atlas_text, [slot.textures[0][1]], parts_dir)
            self.assertEqual(repacked_cnt, 2)
            slot.textures[0] = (slot.textures[0][0], new_pages[0])

            proj = DynIllustProject(main_slot=slot)
            spec = ModTargetSpec("char_002_amiya", "阿米娅", "base_e2")
            out_dir = Path(td) / "out"
            res = export_dyn_illust_mod(
                project=proj,
                spec=spec,
                mod_name="阿米娅_动态立绘测试",
                output_dir=out_dir,
                export_zip=True,
                export_folder=True,
            )
            self.assertIsNotNone(res.zip_path)
            with zipfile.ZipFile(res.zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("modinfo.ini", names)
                self.assertIn("spine/dyn_illust_char_002_amiya.json", names)
                self.assertIn("spine/dyn_illust_char_002_amiya.atlas", names)
                self.assertIn("spine/dyn_illust_char_002_amiya.png", names)

            reimp = import_dyn_illust_from_paths([res.zip_path])
            self.assertIsNotNone(reimp.main_slot)
            self.assertTrue(reimp.main_slot.has_content())

            _cats, mods = scan_mod_library(out_dir)
            self.assertEqual(len(mods), 1)
            self.assertIn("动态立绘", mods[0].tags)

            # 4. Verify Spine 3.8.75 version patching (binary .skel + .json) & untrimmed images/ workspace export
            from app.dyn_illust_ops import (
                export_spine_3875_workspace,
                extract_region_for_spine_images,
                patch_spine_version_for_3875,
            )

            # Binary .skel header: len(hash)+1 + hash + len("3.8.99")+1 + "3.8.99" + payload
            fake_skel = b"\x05abcd\x073.8.99\x01\x02\x03TAIL"
            patched_b, orig_v, changed = patch_spine_version_for_3875(fake_skel, ".skel")
            self.assertTrue(changed)
            self.assertEqual(orig_v, "3.8.99")
            self.assertTrue(patched_b.endswith(b"\x01\x02\x03TAIL"))
            ver_after, ok_after, _ = detect_spine_version(patched_b, ".skel")
            self.assertEqual(ver_after, "3.8.75")
            self.assertTrue(ok_after)

            # Untrimmed canvas restoration check (orig 60x50, trimmed 20x10 at offset_x=10, offset_y=5 -> py=50-5-10=35)
            reg_trim = AtlasRegion(
                name="sub/part_a",
                page_index=0,
                x=0,
                y=0,
                width=20,
                height=10,
                orig_w=60,
                orig_h=50,
                offset_x=10,
                offset_y=5,
                rotate=0,
            )
            pg_src = Image.new("RGBA", (64, 64), (200, 100, 50, 255))
            restored = extract_region_for_spine_images(pg_src, reg_trim)
            self.assertEqual(restored.size, (60, 50))
            self.assertEqual(restored.getpixel((12, 37)), (200, 100, 50, 255))
            self.assertEqual(restored.getpixel((0, 0)), (0, 0, 0, 0))

            ws_dir = Path(td) / "spine3875_ws"
            skel_fp, img_cnt, ov, was_p = export_spine_3875_workspace(slot, ws_dir, stem="dyn_illust_char_002_amiya")
            self.assertTrue(skel_fp.is_file())
            self.assertEqual(img_cnt, 2)
            self.assertEqual(ov, "3.8.99")
            self.assertTrue(was_p)
            self.assertTrue((ws_dir / "images" / "bg_part.png").is_file())
            self.assertTrue((ws_dir / "images" / "hero_part.png").is_file())
            self.assertTrue((ws_dir / "Spine_3.8.75_导入说明.txt").is_file())

            # 5. Verify JSON slot draw-order reordering + Panel layer reorder / Undo / Redo / hide-filtered
            from app.dyn_illust_ops import reorder_json_skeleton_slots_by_regions

            # Originally layer_1 (bg_part) is bottom (index 0) and layer_2 (hero_part) is top (index 1)
            # Passing top_to_bottom = ["bg_part", "hero_part"] puts bg_part ON TOP (index 1)!
            reordered_b = reorder_json_skeleton_slots_by_regions(slot.skel_bytes, ["bg_part", "hero_part"])
            re_summary = inspect_json_skeleton(reordered_b)
            self.assertEqual([s[0] for s in re_summary.slots], ["layer_2", "layer_1"])

            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PyQt5.QtWidgets import QApplication
            from app.config import AppSettings
            from app.ui.dyn_illust_panel import DynIllustPanelWidget

            app = QApplication.instance() or QApplication([])
            panel = DynIllustPanelWidget(AppSettings(), lambda: spec)
            panel._project = DynIllustProject(main_slot=slot)
            panel._capture_base_json()
            panel._capture_orig_page_snapshots()
            panel._refresh_all_views()
            self.assertEqual(panel._draw_order_regions, ["hero_part", "bg_part"])

            # Move bg_part UP -> becomes topmost, JSON updated, undo restores, redo re-applies
            panel._select_region("bg_part", from_assembled=False)
            panel._move_selected_layer(-1)
            self.assertEqual(panel._draw_order_regions, ["bg_part", "hero_part"])
            self.assertEqual([s[0] for s in inspect_json_skeleton(panel._project.main_slot.skel_bytes).slots], ["layer_2", "layer_1"])

            panel.trigger_undo()
            self.assertEqual(panel._draw_order_regions, ["hero_part", "bg_part"])
            panel.trigger_redo()
            self.assertEqual(panel._draw_order_regions, ["bg_part", "hero_part"])

            # Filter "hero" -> 1-click hide filtered -> only hero_part hidden -> undo restores
            panel.layerFilterInput.setText("hero")
            panel._set_filtered_layers_hidden(True)
            self.assertIn("hero_part", panel._xray_hidden_regions)
            self.assertNotIn("bg_part", panel._xray_hidden_regions)
            panel.trigger_undo()
            self.assertNotIn("hero_part", panel._xray_hidden_regions)
            panel.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
