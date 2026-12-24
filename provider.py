from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import QgsProcessingProvider

from .processing_algorithm import LandXMLTinToGeoTIFFAlgorithm
from .alignment_algorithm import LandXMLAlignmentsAlgorithm
from .road_features import (
    ProfileAlgorithm,
    Centerline3DAlgorithm,
    CrossSectionsAlgorithm,
    SurfaceBoundaryAlgorithm,
    StationPointsAlgorithm,
    FeatureLinesAlgorithm,
    BreaklinesAlgorithm,
)
from .complete_export import CompleteRoadDesignAlgorithm
from .grading_algorithm import (
    BasinStorageAlgorithm,
    EarthworkBalanceAlgorithm,
    GradingQuantitiesAlgorithm,
    PlatformLevelsAlgorithm,
    RevisionComparisonAlgorithm,
)
from .dem_tin_algorithm import DemToTinAlgorithm
from .design_shapes_algorithm import DesignShapesAlgorithm
from .corridor_algorithm import (BuildCorridorAlgorithm, CreateSectionProjectAlgorithm, ExportDesignStageAlgorithm,
                                 ExportDxfAlgorithm, ExportRoadsAlgorithm)
from .inspect_algorithm import InspectLandXMLAlgorithm
from .scene_algorithm import Scene3DAlgorithm
from .site_tools_algorithm import EdgeAnalysisAlgorithm, ExportSceneAlgorithm, GradingReportAlgorithm, SurfaceStyleAlgorithm
from .prepare_algorithm import PrepareLandXMLAlgorithm
from .combine_algorithm import CombineLandXMLAlgorithm
from .sections_algorithm import CrossSectionSheetsAlgorithm
from .design_report_algorithm import DesignReportAlgorithm
from .setting_out_algorithm import SettingOutAlgorithm
from .review_algorithm import DesignReviewAlgorithm
from .review_comments_algorithm import AnswerReviewCommentsAlgorithm, LoadReviewCommentsAlgorithm
from .earthworks_algorithm import (
    CorridorQuantitiesAlgorithm,
    ProfileCutFillAlgorithm,
    SurfaceCutFillAlgorithm,
)


class LandXMLTinToGeoTIFFProvider(QgsProcessingProvider):
    PROVIDER_ID = "landxml_tin"

    def id(self):
        return self.PROVIDER_ID

    def name(self):
        return self.tr("LandXML Road & Terrain GIS Tools")

    def displayName(self):
        return self.tr("LandXML Road & Terrain GIS Tools")

    def longName(self):
        return self.tr("LandXML Road & Terrain GIS Tools")

    def icon(self):
        from qgis.PyQt.QtGui import QIcon
        import os

        return QIcon(os.path.join(os.path.dirname(__file__), "icon.png"))

    def tr(self, string):
        return QCoreApplication.translate("LandXMLTinToGeoTIFFProvider", string)

    def loadAlgorithms(self):
        self.addAlgorithm(InspectLandXMLAlgorithm())
        self.addAlgorithm(PrepareLandXMLAlgorithm())
        self.addAlgorithm(CombineLandXMLAlgorithm())
        self.addAlgorithm(LandXMLTinToGeoTIFFAlgorithm())
        self.addAlgorithm(LandXMLAlignmentsAlgorithm())
        self.addAlgorithm(ProfileAlgorithm())
        self.addAlgorithm(Centerline3DAlgorithm())
        self.addAlgorithm(CrossSectionsAlgorithm())
        self.addAlgorithm(SurfaceBoundaryAlgorithm())
        self.addAlgorithm(StationPointsAlgorithm())
        self.addAlgorithm(FeatureLinesAlgorithm())
        self.addAlgorithm(BreaklinesAlgorithm())
        self.addAlgorithm(CompleteRoadDesignAlgorithm())
        self.addAlgorithm(ProfileCutFillAlgorithm())
        self.addAlgorithm(CorridorQuantitiesAlgorithm())
        self.addAlgorithm(SurfaceCutFillAlgorithm())
        self.addAlgorithm(GradingQuantitiesAlgorithm())
        self.addAlgorithm(PlatformLevelsAlgorithm())
        self.addAlgorithm(BasinStorageAlgorithm())
        self.addAlgorithm(EarthworkBalanceAlgorithm())
        self.addAlgorithm(RevisionComparisonAlgorithm())
        self.addAlgorithm(EdgeAnalysisAlgorithm())
        self.addAlgorithm(ExportSceneAlgorithm())
        self.addAlgorithm(GradingReportAlgorithm())
        self.addAlgorithm(SurfaceStyleAlgorithm())
        self.addAlgorithm(Scene3DAlgorithm())
        self.addAlgorithm(CrossSectionSheetsAlgorithm())
        self.addAlgorithm(DesignReportAlgorithm())
        self.addAlgorithm(SettingOutAlgorithm())
        self.addAlgorithm(DesignReviewAlgorithm())
        self.addAlgorithm(LoadReviewCommentsAlgorithm())
        self.addAlgorithm(AnswerReviewCommentsAlgorithm())
        self.addAlgorithm(DesignShapesAlgorithm())
        self.addAlgorithm(DemToTinAlgorithm())
        self.addAlgorithm(CreateSectionProjectAlgorithm())
        self.addAlgorithm(BuildCorridorAlgorithm())
        self.addAlgorithm(ExportRoadsAlgorithm())
        self.addAlgorithm(ExportDesignStageAlgorithm())
        self.addAlgorithm(ExportDxfAlgorithm())
