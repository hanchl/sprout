import SwiftUI

@main
public struct SproutEnglishApp: App {
    @StateObject private var viewModel = LessonSessionViewModel()

    public init() {}

    public var body: some Scene {
        WindowGroup {
            LessonStageView(viewModel: viewModel)
        }
    }
}
