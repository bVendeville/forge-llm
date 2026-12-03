"""
Forge Bridge - Handles JVM initialization and Java class imports.

This module manages the connection between Python and the Forge Java engine
using JPype. It handles classpath discovery, JVM startup, and provides
access to core Forge Java classes.
"""

import os
import glob
from pathlib import Path
from typing import Optional, List
import subprocess


class ForgeBridge:
    """
    Manages the connection to the Forge Java engine.

    This class handles:
    - JVM initialization with correct classpath
    - Java class imports
    - Lifecycle management
    """

    _instance: Optional['ForgeBridge'] = None
    _initialized: bool = False
    _model_initialized: bool = False

    # Core Forge Java classes (populated after JVM start)
    Game = None
    Match = None
    GameRules = None
    GameType = None
    Player = None
    Card = None
    RegisteredPlayer = None
    Deck = None
    ZoneType = None
    PhaseType = None
    SpellAbility = None

    def __new__(cls):
        """Singleton pattern - only one bridge instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """Initialize the bridge (JVM not started until start_jvm called)."""
        pass

    @classmethod
    def get_forge_root(cls) -> Path:
        """Get the Forge project root directory."""
        # This file is in forge/python_wrapper/
        return Path(__file__).parent.parent

    @classmethod
    def find_forge_jars(cls) -> List[str]:
        """
        Find all required Forge JAR files.

        Returns:
            List of paths to JAR files needed for Forge
        """
        forge_root = cls.get_forge_root()
        jars = []

        # Core Forge module JARs (including forge-gui for card database access)
        modules = ['forge-core', 'forge-game', 'forge-ai', 'forge-gui']
        for module in modules:
            jar_pattern = forge_root / module / 'target' / f'{module}-*.jar'
            found = glob.glob(str(jar_pattern))
            # Exclude sources and javadoc jars
            found = [j for j in found if '-sources' not in j and '-javadoc' not in j]
            # If several versions are present (stale builds after an upstream
            # version bump), keep only the newest one per module.
            if len(found) > 1:
                found = [max(found, key=os.path.getmtime)]
            jars.extend(found)

        if len(jars) < 3:
            raise RuntimeError(
                f"Forge JARs not found. Please build Forge first:\n"
                f"  cd {forge_root}\n"
                f"  JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 mvn install -pl forge-gui -am -DskipTests"
            )

        return jars

    @classmethod
    def find_dependency_jars(cls) -> List[str]:
        """
        Find dependency JARs from Maven local repository.

        Returns:
            List of paths to dependency JAR files
        """
        m2_repo = Path.home() / '.m2' / 'repository'
        if not m2_repo.exists():
            return []

        # Key dependencies for Forge - use None to get latest version
        # Format: (group_path, artifact_id, version or None for latest)
        dependencies = [
            ('com/google/guava', 'guava', None),
            ('com/google/guava', 'failureaccess', None),
            ('com/google/code/gson', 'gson', None),
            ('org/apache/commons', 'commons-lang3', None),
            ('commons-io', 'commons-io', None),
            ('com/googlecode', 'minlog', None),
            ('org/jgrapht', 'jgrapht-core', None),
            ('org/jheaps', 'jheaps', None),
            ('io/sentry', 'sentry', None),
            # logging: tinylog since mid-2026 (logback/slf4j kept for older trees)
            ('org/tinylog', 'tinylog-api', None),
            ('org/tinylog', 'tinylog-impl', None),
            ('org/tinylog', 'slf4j-tinylog', None),
            ('ch/qos/logback', 'logback-classic', None),
            ('ch/qos/logback', 'logback-core', None),
            ('org/slf4j', 'slf4j-api', None),
            ('org/apache/commons', 'commons-math3', None),
            ('org/apache/commons', 'commons-text', None),
            ('com/thoughtworks/xstream', 'xstream', None),
            ('xmlpull', 'xmlpull', None),
            ('org/lz4', 'lz4-java', None),
            ('com/google/errorprone', 'error_prone_annotations', None),
            ('org/checkerframework', 'checker-qual', None),
            ('com/google/j2objc', 'j2objc-annotations', None),
            ('org/jupnp', 'org.jupnp', None),
            ('org/jupnp', 'org.jupnp.support', None),
        ]

        jars = []
        for dep in dependencies:
            if len(dep) == 3:
                group_path, artifact, version = dep
            else:
                group_path, artifact = dep
                version = None

            artifact_path = m2_repo / group_path / artifact

            if not artifact_path.exists():
                continue

            if version:
                # Use specific version
                version_path = artifact_path / version
                if version_path.exists():
                    jar_files = list(version_path.glob(f'{artifact}-*.jar'))
                    jar_files = [j for j in jar_files if '-sources' not in str(j) and '-javadoc' not in str(j)]
                    jars.extend(str(j) for j in jar_files)
            else:
                # Find latest version using semantic versioning
                versions = [d for d in artifact_path.iterdir() if d.is_dir()]
                if versions:
                    # Sort by version numbers properly
                    def version_key(v):
                        """Convert version string to tuple for proper sorting."""
                        name = v.name
                        # Remove suffixes like -jre, -android, etc.
                        base = name.split('-')[0]
                        parts = base.split('.')
                        result = []
                        for p in parts:
                            try:
                                result.append(int(p))
                            except ValueError:
                                result.append(0)
                        return tuple(result)

                    latest = sorted(versions, key=version_key)[-1]
                    jar_files = list(latest.glob(f'{artifact}-*.jar'))
                    jar_files = [j for j in jar_files if '-sources' not in str(j) and '-javadoc' not in str(j)]
                    jars.extend(str(j) for j in jar_files)

        return jars

    @classmethod
    def build_classpath(cls) -> str:
        """
        Build the full classpath for Forge.

        Returns:
            Classpath string (colon-separated on Unix)
        """
        jars = cls.find_forge_jars() + cls.find_dependency_jars()
        return os.pathsep.join(jars)

    @classmethod
    def start_jvm(cls, java_home: Optional[str] = None, jvm_args: Optional[List[str]] = None):
        """
        Start the JVM with Forge on the classpath.

        Args:
            java_home: Path to Java 17+ installation (auto-detected if None)
            jvm_args: Additional JVM arguments (e.g., ['-Xmx2g'])
        """
        if cls._initialized:
            return

        import jpype
        import jpype.imports

        if jpype.isJVMStarted():
            cls._initialized = True
            cls._import_java_classes()
            return

        # Find Java 17+: an explicit argument, then $JAVA_HOME, then common paths
        if java_home is None and os.environ.get('JAVA_HOME') and os.path.exists(os.environ['JAVA_HOME']):
            java_home = os.environ['JAVA_HOME']
        if java_home is None:
            java_homes = [
                '/usr/lib/jvm/java-17-openjdk-amd64',
                '/usr/lib/jvm/java-1.17.0-openjdk-amd64',
                '/usr/lib/jvm/java-21-openjdk-amd64',
                '/usr/lib/jvm/java-1.21.0-openjdk-amd64',
            ]
            for jh in java_homes:
                if os.path.exists(jh):
                    java_home = jh
                    break

        if java_home is None:
            raise RuntimeError("Java 17+ not found. Please install or specify java_home.")

        # Build classpath
        classpath = cls.build_classpath()

        # Default JVM args
        if jvm_args is None:
            jvm_args = ['-Xmx1g']

        # Find JVM path for Java 17+
        jvm_path = None
        if java_home:
            possible_paths = [
                os.path.join(java_home, 'lib', 'server', 'libjvm.so'),
                os.path.join(java_home, 'lib', 'libjvm.so'),
                os.path.join(java_home, 'jre', 'lib', 'server', 'libjvm.so'),
            ]
            for p in possible_paths:
                if os.path.exists(p):
                    jvm_path = p
                    break

        if jvm_path is None:
            jvm_path = jpype.getDefaultJVMPath()

        print(f"Using JVM: {jvm_path}")

        # Start JVM
        jpype.startJVM(
            jvm_path,
            *jvm_args,
            classpath=classpath,
            convertStrings=True,
        )

        cls._initialized = True
        cls._import_java_classes()

    @classmethod
    def _import_java_classes(cls):
        """Import core Forge Java classes after JVM is started."""
        import jpype
        from jpype import JProxy

        forge_root = cls.get_forge_root()

        # Set up headless GUI interface for card database access
        cls._setup_headless_gui(forge_root)

        # Initialize the Localizer with language resources
        lang_dir = forge_root / 'forge-gui' / 'res' / 'languages'
        from forge.util import Localizer
        localizer = Localizer.getInstance()
        localizer.initialize("en-US", str(lang_dir))

        # Initialize Lang for card text processing
        from forge.util import Lang
        Lang.createInstance("en-US")

        # Now import the game classes
        from forge.game import Game, Match, GameRules, GameType, GameStage
        from forge.game.player import Player, RegisteredPlayer
        from forge.game.card import Card
        from forge.game.zone import ZoneType
        from forge.game.phase import PhaseType
        from forge.game.spellability import SpellAbility
        from forge.deck import Deck
        from forge import LobbyPlayer

        cls.Game = Game
        cls.Match = Match
        cls.GameRules = GameRules
        cls.GameType = GameType
        cls.GameStage = GameStage
        cls.Player = Player
        cls.RegisteredPlayer = RegisteredPlayer
        cls.Card = Card
        cls.Deck = Deck
        cls.ZoneType = ZoneType
        cls.PhaseType = PhaseType
        cls.SpellAbility = SpellAbility
        cls.LobbyPlayer = LobbyPlayer

    @classmethod
    def _setup_headless_gui(cls, forge_root: Path):
        """Set up a headless GUI interface for card database access."""
        import jpype
        from jpype import JProxy

        # Assets directory (forge-gui/res)
        assets_dir = str(forge_root / 'forge-gui' / '') + os.sep

        # Report the version of the forge-gui jar actually on the classpath
        # (e.g. "2.0.17-SNAPSHOT") instead of a hard-coded one that goes stale.
        forge_version = "unknown"
        for jar in cls.find_forge_jars():
            name = os.path.basename(jar)
            if name.startswith('forge-gui-') and name.endswith('.jar'):
                forge_version = name[len('forge-gui-'):-len('.jar')]

        # Create a headless IGuiBase implementation
        class HeadlessGuiBase:
            """Minimal IGuiBase implementation for headless card database access."""

            def isRunningOnDesktop(self):
                return True

            def isLibgdxPort(self):
                return False

            def getCurrentVersion(self):
                return forge_version

            def getAssetsDir(self):
                return assets_dir

            def getImageFetcher(self):
                return None

            def invokeInEdtNow(self, runnable):
                runnable.run()

            def invokeInEdtLater(self, runnable):
                runnable.run()

            def invokeInEdtAndWait(self, proc):
                proc.run()

            def isGuiThread(self):
                return True

            def getSkinIcon(self, skinProp):
                return None

            def getUnskinnedIcon(self, path):
                return None

            def getCardArt(self, card, *args):
                return None

            def createLayeredImage(self, card, background, overlayFilename, opacity):
                return None

            def showBugReportDialog(self, title, text, showExitAppBtn):
                pass

            def showImageDialog(self, image, message, title):
                pass

            def showOptionDialog(self, message, title, icon, options, defaultOption):
                return 0

            def showInputDialog(self, message, title, icon, initialInput, inputOptions, isNumeric):
                return ""

            def getChoices(self, message, min_val, max_val, choices, selected, display):
                from java.util import ArrayList
                return ArrayList()

            def order(self, title, top, remainingMin, remainingMax, sourceChoices, destChoices):
                from java.util import ArrayList
                return ArrayList()

            def showFileDialog(self, title, defaultDir):
                return ""

            def getSaveFile(self, defaultFile):
                return None

            def download(self, service, callback):
                pass

            def refreshSkin(self):
                pass

            def showCardList(self, title, message, cardList):
                pass

            def showBoxedProduct(self, title, message, cardList):
                return False

            def chooseCard(self, title, message, cardList):
                return None

            def getAvatarCount(self):
                return 0

            def getSleevesCount(self):
                return 0

            def copyToClipboard(self, text):
                pass

            def browseToUrl(self, url):
                pass

            def isSupportedAudioFormat(self, file):
                return False

            def createAudioClip(self, filename):
                return None

            def createAudioMusic(self, filename):
                return None

            def startAltSoundSystem(self, filename, isSynchronized):
                pass

            def clearImageCache(self):
                pass

            def showSpellShop(self):
                pass

            def showBazaar(self):
                pass

            def getNewGuiGame(self):
                return None

            def hostMatch(self):
                return None

            def runBackgroundTask(self, message, task):
                task.run()

            def encodeSymbols(self, s, formatReminderText):
                return s

            def preventSystemSleep(self, preventSleep):
                pass

            def getScreenScale(self):
                return 1.0

            def getUpnpPlatformService(self):
                return None

        # Register the headless GUI
        from forge.gui.interfaces import IGuiBase
        from forge.gui import GuiBase

        headless_gui = JProxy(IGuiBase, inst=HeadlessGuiBase())
        GuiBase.setInterface(headless_gui)

    @classmethod
    def init_forge_model(cls, disable_deckgen: bool = True):
        """
        Run Forge's full headless bootstrap (``FModel.initialize``).

        This loads preferences, the card database, editions, translations and
        AI profiles -- everything the engine and the human-play helper code rely
        on at runtime. It is the proper, supported way to prepare Forge for a
        real game (the same call ``SimulateMatch`` uses), and is fast (~2s).

        Args:
            disable_deckgen: Skip building the (slow) deck-generation matrices,
                which are not needed for playing games.

        Returns:
            The Forge ``FModel`` class (already initialized).
        """
        if not cls._initialized:
            cls.start_jvm()

        from forge.model import FModel

        if cls._model_initialized:
            return FModel

        from jpype import JProxy

        adjust = None
        if disable_deckgen:
            from forge.localinstance.properties.ForgePreferences import FPref

            class _AdjustPrefs:
                def apply(self, prefs):
                    try:
                        prefs.setPref(FPref.DECKGEN_CARDBASED, "false")
                    except Exception:
                        pass
                    return None

            adjust = JProxy("java.util.function.Function", inst=_AdjustPrefs())

        FModel.initialize(None, adjust)
        cls._model_initialized = True
        return FModel

    @classmethod
    def init_card_database(cls, lazy_load: bool = True):
        """
        Initialize the card database.

        Args:
            lazy_load: If True, cards are loaded on demand (faster startup)

        Returns:
            StaticData instance with loaded cards
        """
        if not cls._initialized:
            raise RuntimeError("JVM not started. Call start_jvm() first.")

        from forge import CardStorageReader, StaticData, ImageKeys
        from forge.localinstance.properties import ForgeConstants
        from java.util import HashMap

        # Initialize ImageKeys with empty cache directories (we don't need images)
        empty_map = HashMap()
        ImageKeys.initializeDirs(
            "",  # cards dir
            empty_map,  # cards subdir map
            "",  # tokens
            "",  # icons
            "",  # boosters
            "",  # fatpacks
            "",  # boosterboxes
            "",  # precons
            ""   # tournamentpacks
        )

        print(f"Loading card database from {ForgeConstants.CARD_DATA_DIR}...")

        # Create card reader
        reader = CardStorageReader(ForgeConstants.CARD_DATA_DIR, None, lazy_load)

        # Try to create custom card reader (optional)
        custom_reader = None
        try:
            custom_reader = CardStorageReader(ForgeConstants.USER_CUSTOM_CARDS_DIR, None, lazy_load)
        except Exception:
            pass

        # Create StaticData instance
        static_data = StaticData(
            reader,
            custom_reader,
            ForgeConstants.EDITIONS_DIR,
            ForgeConstants.USER_CUSTOM_EDITIONS_DIR,
            ForgeConstants.BLOCK_DATA_DIR,
            "Latest Art All Editions",
            True,  # enableUnknownCards
            False  # loadNonLegalCards
        )

        print(f"Card database loaded!")
        return static_data

    @classmethod
    def get_card(cls, name: str, set_code: str = None):
        """
        Get a card by name from the database.

        Args:
            name: Card name (e.g., "Lightning Bolt")
            set_code: Optional set code (e.g., "M10")

        Returns:
            PaperCard object
        """
        from forge import StaticData
        static_data = StaticData.instance()

        if static_data is None:
            cls.init_forge_model()
            static_data = StaticData.instance()

        cards_db = static_data.getCommonCards()
        if set_code:
            card = cards_db.getCard(name, set_code)
        else:
            card = cards_db.getCard(name)

        if card is None:
            raise ValueError(f"Card not found: {name}")

        return card

    @classmethod
    def shutdown_jvm(cls):
        """Shutdown the JVM (cannot be restarted in same process)."""
        import jpype
        if jpype.isJVMStarted():
            jpype.shutdownJVM()
            cls._initialized = False

    @classmethod
    def is_initialized(cls) -> bool:
        """Check if the JVM is initialized."""
        return cls._initialized


# Convenience function
def init_forge(java_home: Optional[str] = None, jvm_args: Optional[List[str]] = None) -> ForgeBridge:
    """
    Initialize Forge and return the bridge instance.

    Args:
        java_home: Path to Java 17+ installation
        jvm_args: Additional JVM arguments

    Returns:
        ForgeBridge instance
    """
    bridge = ForgeBridge()
    bridge.start_jvm(java_home, jvm_args)
    return bridge


def boot(java_home: Optional[str] = None, jvm_args: Optional[List[str]] = None) -> ForgeBridge:
    """
    Fully prepare Forge for playing games: start the JVM and run the headless
    model bootstrap (card database, preferences, AI profiles, ...).

    This is the one call you need before creating a :class:`ForgeGame`.

    Returns:
        ForgeBridge instance (model initialized).
    """
    bridge = ForgeBridge()
    bridge.start_jvm(java_home, jvm_args)
    bridge.init_forge_model()
    return bridge
